"""Peringatan bearish untuk investor: level, aturan, dampak ke risk (blokir BUY) & portofolio (SELL)."""

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from aldef.core import repo
from aldef.core.config import BearishConfig
from aldef.core.marketdata import Bars
from aldef.core.models import Freshness
from aldef.modules import bearish as bm
from aldef.modules import portfolio as pf_mod
from aldef.modules import risk as risk_mod
from tests.fakes import make_bars

UTC = timezone.utc
AS_OF = datetime(2026, 11, 30, 21, 0, tzinfo=UTC)


def series(path: list[tuple[int, float]], wiggle: float = 2.0) -> pd.DataFrame:
    """Harga dari titik-titik (jumlah sesi, harga akhir) + gelombang sinus agar ada swing high/low."""
    total = sum(n for n, _ in path)
    idx = make_bars("XNYS", date(2023, 1, 1), date(2026, 11, 30)).index[-total:]
    vals, start = [], 100.0
    for n, end in path:
        vals += list(np.linspace(start, end, n, endpoint=False))
        start = end
    vals = np.array(vals) + wiggle * np.sin(np.arange(total) / 4)
    return pd.DataFrame({"open": vals, "high": vals * 1.01, "low": vals * 0.99, "close": vals,
                         "volume": 1e6}, index=idx)


def bars(df, freshness=Freshness.OK):
    return Bars("X", "NASDAQ", "fake", df, AS_OF, AS_OF, freshness, 0, "")


CFG = BearishConfig()


def test_downtrend_is_bearish():
    b = bm.assess(bars(series([(200, 160), (160, 90)])), CFG, "X")
    assert b.level == "BEARISH" and b.score >= CFG.levels.bearish_min
    on = {r.rule for r in b.active}
    assert {"bear_death_cross", "bear_below_ema200", "bear_drawdown", "bear_ema200_falling"} <= on
    assert b.values["cross"] == "death" and b.values["drawdown_pct"] > 20
    assert "hindari beli baru" in b.advice


def test_uptrend_is_aman():
    b = bm.assess(bars(series([(360, 180)])), CFG, "X")
    assert b.level == "AMAN"
    assert not any(r.passed for r in b.rules if r.rule in ("bear_death_cross", "bear_below_ema200"))


def test_pullback_in_uptrend_is_not_bearish():
    """Koreksi tajam tapi tren utama masih naik (EMA50 > EMA200, close > EMA200) → bukan BEARISH."""
    b = bm.assess(bars(series([(300, 200), (25, 178)], wiggle=0.5)), CFG, "X")
    assert b.level in ("AMAN", "WASPADA")


def test_short_history_and_stale_are_unknown():
    short = bm.assess(bars(series([(150, 90)])), CFG, "X")
    assert short.level == "UNKNOWN" and short.score is None and "histori" in short.note
    stale = bm.assess(bars(series([(200, 160), (160, 90)]), Freshness.STALE), CFG, "X")
    assert stale.level == "UNKNOWN" and "stale" in stale.note
    assert bm.assess(None, CFG, "X").level == "UNKNOWN"


def test_last_cross_reports_golden_after_recovery():
    b = bm.assess(bars(series([(150, 160), (120, 80), (120, 200)])), CFG, "X")
    assert b.values["cross"] == "golden" and b.values["cross_ago"] is not None


def test_config_validation():
    with pytest.raises(ValueError):
        BearishConfig(levels={"waspada_min": 70, "bearish_min": 50})
    with pytest.raises(ValueError):
        BearishConfig(fast_ema=200, long_ema=50)


def test_risk_blocks_buy_when_bearish(cfg):
    base = dict(market="NASDAQ", ticker="X", currency="USD", entry=100.0, stop_loss=95.0, target=115.0,
                today=date(2026, 11, 30), regime="RISK_ON", earnings_dates=[], suspended=False)
    blocked = risk_mod.evaluate_buy(risk_mod.RiskInput(**base, bearish_level="BEARISH"), cfg.risk)
    rule = next(r for r in blocked.rules if r.rule == "not_bearish")
    assert not rule.passed and blocked.verdict.value == "BLOCK"
    ok = risk_mod.evaluate_buy(risk_mod.RiskInput(**base, bearish_level="WASPADA"), cfg.risk)
    assert next(r for r in ok.rules if r.rule == "not_bearish").passed
    unknown = risk_mod.evaluate_buy(risk_mod.RiskInput(**base, bearish_level=None), cfg.risk)
    assert next(r for r in unknown.rules if r.rule == "not_bearish").passed  # data kurang → tidak memblokir


def test_portfolio_sells_on_confirmed_bearish(cfg):
    df = series([(200, 160), (160, 90)])
    b = bars(df)
    pos = pf_mod.Position(ticker="X", market="NASDAQ", quantity=1, unit="share", avg_price=100)
    pv = pf_mod.value_portfolio(pf_mod.PortfolioFile(positions=[pos]), {"X": b}, cfg.risk, None).positions[0]
    no_ema = cfg.portfolio.model_copy(update={"exit_rules": cfg.portfolio.exit_rules.model_copy(
        update={"trend_break_ema": None})})
    sig = pf_mod.exit_signal(pv, b, no_ema, bearish=bm.assess(b, CFG, "X"))
    assert sig.action.value == "SELL" and [r.rule for r in sig.triggered_rules] == ["bearish_trend"]
    assert pf_mod.exit_signal(pv, b, no_ema).action.value == "HOLD"  # tanpa modul bearish


def test_pipeline_stores_alert_and_overview_query(make_svc_factory, engine):
    from aldef.pipeline.runner import run_market
    from tests.test_pipeline import frames

    now = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)
    f = frames()
    down = series([(200, 160), (160, 90)])
    down.index = f["BRKO"].index[-len(down):]
    f["DOWN"] = down
    svc = make_svc_factory(now, frames=f)
    run = run_market(svc, "NASDAQ", "premarket", tickers=["DOWN", "BRKO"])
    t = next(x for x in run.tickers if x.ticker == "DOWN")
    assert t.bearish.level == "BEARISH"
    rows = repo.latest_bearish(engine, since=now - timedelta(days=1))
    assert [r["ticker"] for r in rows] == ["DOWN"] and rows[0]["level"] == "BEARISH"
    html = open(run.report_paths[-1], encoding="utf-8").read() if run.report_paths else ""
    assert "Peringatan bearish" in html and "DOWN" in html
