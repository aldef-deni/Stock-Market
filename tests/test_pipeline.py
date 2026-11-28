"""End-to-end pipeline dengan provider palsu (tanpa jaringan): rekomendasi, BLOCK, dedupe,
SELL dari portfolio, owner approval, laporan, dan pencatatan event."""

import json
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa

from aldef.core import repo, schema
from aldef.core.events import EventLogger
from aldef.core.marketdata import MarketData
from aldef.core.storage import ParquetCache
from aldef.pipeline.runner import Services, run_market
from tests.fakes import FakeFxProvider, FakePriceProvider, make_bars

UTC = timezone.utc
NOW = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)  # Senin, NYSE sudah close


def trend(n_end=date(2026, 11, 30), start=100.0, end=160.0):
    df = make_bars("XNYS", date(2025, 9, 1), n_end)
    vals = np.linspace(start, end, len(df))
    return pd.DataFrame({"open": vals, "high": vals * 1.01, "low": vals * 0.99, "close": vals,
                         "volume": 1e6}, index=df.index)


def breakout(end=date(2026, 11, 30)):
    df = make_bars("XNYS", date(2025, 6, 2), end, start_price=100, drift=0.0008, vol=0.008, seed=3).copy()
    prior_max = df["high"].iloc[-21:-1].max()
    last = df.index[-1]
    close = prior_max * 1.04
    df.loc[last, ["open", "close", "high", "low", "volume"]] = [df["close"].iloc[-2], close, close * 1.003,
                                                                 df["close"].iloc[-2] * 0.998, 3e6]
    return df


def frames(vix=15.0, stale_ticker=False):
    f = {"^IXIC": trend(), "^GSPC": trend(), "^TNX": trend(start=4.2, end=4.2),
         "^VIX": trend(start=vix, end=vix), "BRKO": breakout(), "FLAT": trend(start=50, end=50)}
    if stale_ticker:
        f["BRKO"] = breakout(end=date(2026, 11, 24))
    return f


def fx():
    days = pd.bdate_range("2026-10-01", "2026-11-30")
    return FakeFxProvider(pd.Series(16_000.0, index=days))


@pytest.fixture()
def make_svc(cfg, engine, tmp_path):
    def _make(frames_=None, portfolio=None, fail=None):
        app = cfg.model_copy(update={"settings": cfg.settings.model_copy(update={
            "app": cfg.settings.app.model_copy(update={"reports_dir": str(tmp_path / "reports"),
                                                       "data_dir": str(tmp_path / "data")})})})
        pf_path = tmp_path / "portfolio.json"
        if portfolio is not None:
            pf_path.write_text(json.dumps(portfolio), encoding="utf-8")
        app = app.model_copy(update={"portfolio": app.portfolio.model_copy(update={"file": str(pf_path)})})
        events = EventLogger(tmp_path / "logs", engine)
        md = MarketData(FakePriceProvider(frames_ or frames(), fail=fail), fx(), ParquetCache(tmp_path / "ohlcv"),
                        engine=engine, events=events, now_fn=lambda: NOW)
        return Services(cfg=app, md=md, events=events, engine=engine,
                        news_providers=lambda m: [], sector_fn=lambda t, m: ("Technology", "test"),
                        corporate_events_fn=lambda t: [], ipo_records_fn=lambda m: [], macro_fn=lambda m: None,
                        fundamentals_fn=lambda t, m: None, now_fn=lambda: NOW)
    return _make


def rec_of(run, ticker):
    return next(t for t in run.tickers if t.ticker == ticker)


def test_full_run_creates_pending_buy(make_svc, engine, tmp_path):
    run = run_market(make_svc(), "NASDAQ", "premarket", tickers=["BRKO", "FLAT"])
    assert run.regime.regime.value == "RISK_ON"
    t = rec_of(run, "BRKO")
    r = t.recommendation
    assert r is not None and r.action.value == "BUY", [x.rule for x in (r.risk_reasons if r else [])]
    assert r.status.value == "PENDING" and r.risk_verdict.value == "PASS"
    assert r.unit == "share" and r.quantity >= 1
    assert r.stop_loss < r.entry < r.target and r.reward_risk >= 2.0
    assert r.max_loss_idr == pytest.approx(r.max_loss * 16_000)
    assert r.data_freshness.as_of == datetime(2026, 11, 30, 21, 0, tzinfo=UTC)
    assert any(s.provider == "fake" for s in r.sources) and any(s.provider == "fakefx" for s in r.sources)
    assert all(x.rule.split(".")[0] in {"trading", "market", "news", "portfolio", "scoring", "valuation"}
               for x in r.rules_passed + r.rules_failed)
    # FLAT tidak menghasilkan rekomendasi
    assert rec_of(run, "FLAT").recommendation is None

    with engine.connect() as c:
        assert c.execute(sa.select(sa.func.count()).select_from(schema.recommendations)).scalar() == 1
        assert c.execute(sa.select(schema.runs.c.status)).scalar() == "ok"
        assert c.execute(sa.select(sa.func.count()).select_from(schema.signals)).scalar() == 4
        assert c.execute(sa.select(sa.func.count()).select_from(schema.market_regimes)).scalar() == 1
        assert c.execute(sa.select(sa.func.count()).select_from(schema.events)).scalar() > 5
    assert list((tmp_path / "logs").glob("events-*.jsonl"))

    md_path = next(p for p in run.report_paths if p.endswith(".md"))
    text = open(md_path, encoding="utf-8").read()
    assert "BRKO" in text and "Alat bantu riset, bukan saran keuangan" in text and "WIB" in text
    html = open(next(p for p in run.report_paths if p.endswith(".html")), encoding="utf-8").read()
    assert "<table>" in html and "BRKO" in html
    assert md_path.endswith("2026-12-01_NASDAQ_premarket.md")  # tanggal WIB


def test_rerun_same_session_is_deduped(make_svc, engine):
    svc = make_svc()
    run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])
    run2 = run_market(svc, "NASDAQ", "postclose", tickers=["BRKO"])
    t = rec_of(run2, "BRKO")
    assert t.created is False and t.stored_id
    with engine.connect() as c:
        assert c.execute(sa.select(sa.func.count()).select_from(schema.recommendations)).scalar() == 1


def test_risk_off_blocks_buy(make_svc):
    run = run_market(make_svc(frames(vix=35)), "NASDAQ", "premarket", tickers=["BRKO"])
    assert run.regime.regime.value == "RISK_OFF"
    r = rec_of(run, "BRKO").recommendation
    assert r.status.value == "BLOCKED" and r.risk_verdict.value == "BLOCK"
    assert "risk.regime_allowed" in [x.rule for x in r.risk_reasons if not x.passed]


def test_stale_ticker_never_pending(make_svc):
    run = run_market(make_svc(frames(stale_ticker=True)), "NASDAQ", "premarket", tickers=["BRKO"])
    t = rec_of(run, "BRKO")
    assert t.bars.freshness.value == "stale"
    if t.recommendation is not None:
        assert t.recommendation.status.value == "BLOCKED"
        assert "risk.data_fresh" in [x.rule for x in t.recommendation.risk_reasons if not x.passed]


def test_provider_failure_for_one_ticker_does_not_stop_run(make_svc):
    run = run_market(make_svc(fail={"FLAT"}), "NASDAQ", "premarket", tickers=["FLAT", "BRKO"])
    assert rec_of(run, "FLAT").bars.freshness.value == "missing"
    assert rec_of(run, "BRKO").recommendation.status.value == "PENDING"


def test_held_position_stop_hit_gives_sell(make_svc):
    f = frames()
    f["FLAT"] = trend(start=50, end=40)  # turun di bawah stop 45
    pf = {"positions": [{"ticker": "FLAT", "market": "NASDAQ", "quantity": 10, "unit": "share",
                         "avg_price": 50, "stop_loss": 45, "target": 70, "sector": "Technology"}]}
    run = run_market(make_svc(f, portfolio=pf), "NASDAQ", "postclose", tickers=[])
    t = rec_of(run, "FLAT")
    r = t.recommendation
    assert r.action.value == "SELL" and r.status.value == "PENDING"
    assert r.quantity == 10 and r.unit == "share"
    assert "portfolio.stop_hit" in [x.rule for x in r.rules_passed]
    pv = run.snapshot.positions[0]
    assert pv.pnl == pytest.approx(-100) and pv.pnl_idr == pytest.approx(-1_600_000)


def test_held_position_blocks_new_buy_on_same_ticker(make_svc):
    pf = {"positions": [{"ticker": "BRKO", "market": "NASDAQ", "quantity": 1, "unit": "share",
                         "avg_price": 90, "stop_loss": 50, "target": 500, "sector": "Technology"}]}
    run = run_market(make_svc(portfolio=pf), "NASDAQ", "premarket", tickers=["BRKO"])
    t = rec_of(run, "BRKO")
    assert t.exit is not None  # diperlakukan sebagai posisi (HOLD/SELL), bukan kandidat BUY
    assert t.recommendation is None or t.recommendation.action.value != "BUY"


def test_owner_approval_flow(make_svc, engine):
    run = run_market(make_svc(), "NASDAQ", "premarket", tickers=["BRKO"])
    rec_id = rec_of(run, "BRKO").stored_id
    out = repo.decide(engine, rec_id, "APPROVED", channel="cli", decided_at=NOW, actor="owner")
    assert out["status"] == "APPROVED"
    assert repo.get_recommendation(engine, rec_id)["status"] == "APPROVED"
    with pytest.raises(repo.DecisionError):
        repo.decide(engine, rec_id, "REJECTED", channel="cli", decided_at=NOW)
    with pytest.raises(repo.DecisionError):
        repo.decide(engine, "tidak-ada", "APPROVED", channel="cli", decided_at=NOW)


def test_blocked_cannot_be_approved(make_svc, engine):
    run = run_market(make_svc(frames(vix=35)), "NASDAQ", "premarket", tickers=["BRKO"])
    rec_id = rec_of(run, "BRKO").stored_id
    with pytest.raises(repo.DecisionError, match="BLOCKED"):
        repo.decide(engine, rec_id, "APPROVED", channel="cli", decided_at=NOW)


def test_stored_recommendation_matches_spec_format(make_svc, engine):
    run = run_market(make_svc(), "NASDAQ", "premarket", tickers=["BRKO"])
    r = rec_of(run, "BRKO").recommendation.to_json_dict()
    assert set(r) == {"id", "created_at", "market", "ticker", "currency", "action", "setup", "entry",
                      "stop_loss", "target", "quantity", "unit", "max_loss", "max_loss_idr", "reward_risk",
                      "scores", "rules_passed", "rules_failed", "risk_verdict", "risk_reasons",
                      "data_freshness", "sources", "status"}
    assert set(r["scores"]) == {"market", "trading", "news", "portfolio", "valuation", "total"}
    row = repo.get_recommendation(engine, rec_of(run, "BRKO").stored_id)
    assert row["rules_passed"] and row["data_freshness"]["provider"] == "fake"


def test_intraday_only_checks_positions(make_svc):
    run = run_market(make_svc(), "NASDAQ", "intraday")
    assert run.tickers == []  # tidak ada posisi → tidak ada yang diperiksa
