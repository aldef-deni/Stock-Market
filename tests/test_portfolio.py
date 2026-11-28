"""Modul portfolio: file JSON, valuasi multi-mata uang, P/L USD & IDR, aturan keluar, skor, dividen."""

import json
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from aldef.core.marketdata import Bars
from aldef.core.models import Action, DataPoint, Freshness, Source
from aldef.modules import portfolio as pfm
from aldef.providers.base import CorporateEvent

UTC = timezone.utc
AS_OF = datetime(2026, 11, 27, 21, 0, tzinfo=UTC)
FX = DataPoint(name="USDIDR", value=16_000.0, source=Source(provider="fakefx", as_of=AS_OF))


def bars(ticker, closes, freshness=Freshness.OK, market="NASDAQ"):
    closes = np.asarray(closes, dtype=float)
    idx = pd.bdate_range("2026-01-01", periods=len(closes))
    df = pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1e6}, index=idx)
    return Bars(ticker, market, "fake", df, AS_OF, AS_OF, freshness, 0, "")


def pf_file(**kw):
    data = {"positions": [
        {"ticker": "BBRI.JK", "market": "IDX", "quantity": 10, "unit": "lot", "avg_price": 4000,
         "stop_loss": 3700, "target": 4600, "sector": "Financial Services"},
        {"ticker": "AAPL", "market": "NASDAQ", "quantity": 5, "unit": "share", "avg_price": 300,
         "stop_loss": 280, "target": 400, "sector": "Technology"},
    ], "dividends": []}
    data.update(kw)
    return pfm.PortfolioFile.model_validate(data)


def test_load_example_file(cfg):
    pf, note = pfm.load_portfolio(cfg.root / "data" / "portfolio.example.json")
    assert note is None and len(pf.positions) == 2


def test_missing_file_is_empty_with_note(tmp_path):
    pf, note = pfm.load_portfolio(tmp_path / "portfolio.json")
    assert pf.positions == [] and "tidak ditemukan" in note


def test_unit_must_match_market():
    with pytest.raises(ValidationError):
        pfm.PortfolioFile.model_validate({"positions": [
            {"ticker": "BBRI.JK", "market": "IDX", "quantity": 1000, "unit": "share", "avg_price": 4000}]})


def test_duplicate_ticker_rejected():
    p = {"ticker": "AAPL", "market": "NASDAQ", "quantity": 1, "unit": "share", "avg_price": 1}
    with pytest.raises(ValidationError):
        pfm.PortfolioFile.model_validate({"positions": [p, p]})


def test_valuation_multi_currency(cfg):
    snap = pfm.value_portfolio(pf_file(), {"BBRI.JK": bars("BBRI.JK", [4500] * 60, market="IDX"),
                                           "AAPL": bars("AAPL", [320] * 60)}, cfg.risk, FX)
    bbri, aapl = snap.positions
    assert bbri.shares == 1_000 and bbri.cost == 4_000_000 and bbri.market_value == 4_500_000
    assert bbri.pnl == 500_000 and bbri.pnl_pct == 12.5
    assert bbri.pnl_idr == 500_000 and bbri.pnl_usd == pytest.approx(31.25)
    assert aapl.pnl == 100 and aapl.pnl_idr == 1_600_000 and aapl.pnl_usd == 100
    assert snap.totals["IDR"]["value"] == 4_500_000 and snap.totals["USD"]["value"] == 1_600
    assert snap.total_value_idr == 4_500_000 + 1_600 * 16_000
    assert snap.total_pnl_idr == 500_000 + 1_600_000


def test_valuation_without_fx(cfg):
    snap = pfm.value_portfolio(pf_file(), {"BBRI.JK": bars("BBRI.JK", [4500] * 60, market="IDX"),
                                           "AAPL": bars("AAPL", [320] * 60)}, cfg.risk, None)
    aapl = snap.positions[1]
    assert aapl.pnl == 100 and aapl.pnl_idr is None
    assert snap.total_value_idr is None and any("total IDR" in n for n in snap.notes)


def test_missing_price_marked_and_exposure_uses_cost(cfg):
    snap = pfm.value_portfolio(pf_file(), {}, cfg.risk, FX)
    assert snap.positions[0].market_value is None
    assert snap.positions[0].last_price.freshness == Freshness.MISSING
    exp = {e.ticker: e.market_value for e in snap.exposures()}
    assert exp["BBRI.JK"] == 4_000_000


def _pv(cfg, closes, freshness=Freshness.OK):
    pf = pf_file()
    b = bars("AAPL", closes, freshness)
    snap = pfm.value_portfolio(pf, {"AAPL": b}, cfg.risk, FX)
    return snap.positions[1], b


def test_exit_stop_hit(cfg):
    pv, b = _pv(cfg, [300] * 59 + [279])
    sig = pfm.exit_signal(pv, b, cfg.portfolio)
    assert sig.action == Action.SELL
    assert "stop_hit" in [r.rule for r in sig.triggered_rules]


def test_exit_target_hit(cfg):
    pv, b = _pv(cfg, list(np.linspace(300, 390, 59)) + [405])
    sig = pfm.exit_signal(pv, b, cfg.portfolio)
    assert sig.action == Action.SELL and "target_hit" in [r.rule for r in sig.triggered_rules]


def test_exit_trend_break(cfg):
    pv, b = _pv(cfg, [340] * 59 + [310])  # close < EMA50 tapi di atas stop
    sig = pfm.exit_signal(pv, b, cfg.portfolio)
    assert sig.action == Action.SELL
    assert [r.rule for r in sig.triggered_rules] == ["close_below_ema50"]


def test_hold_when_nothing_triggered(cfg):
    pv, b = _pv(cfg, list(np.linspace(300, 340, 60)))
    sig = pfm.exit_signal(pv, b, cfg.portfolio)
    assert sig.action == Action.HOLD and sig.triggered_rules == []


def test_stale_price_never_triggers_exit(cfg):
    pv, b = _pv(cfg, [300] * 59 + [250], Freshness.STALE)
    sig = pfm.exit_signal(pv, b, cfg.portfolio)
    assert sig.action == Action.HOLD
    assert not sig.rules[0].passed  # data_fresh gagal → tercatat


def test_candidate_score(cfg):
    snap = pfm.value_portfolio(pf_file(), {"BBRI.JK": bars("BBRI.JK", [4500] * 60, market="IDX")}, cfg.risk, FX)
    # Sektor finansial IDR: 4,5jt dari modal 100jt = 4,5% dari batas 25% → skor 82
    s, rules = pfm.candidate_score("BMRI.JK", "Financial Services", "IDR", snap, cfg.risk, cfg.portfolio)
    assert s == pytest.approx(82.0)
    s2, _ = pfm.candidate_score("TLKM.JK", "Communication Services", "IDR", snap, cfg.risk, cfg.portfolio)
    assert s2 == 100.0
    s3, r3 = pfm.candidate_score("BBRI.JK", "Financial Services", "IDR", snap, cfg.risk, cfg.portfolio)
    assert s3 == 0.0 and not r3[0].passed
    s4, _ = pfm.candidate_score("XXXX.JK", None, "IDR", snap, cfg.risk, cfg.portfolio)
    assert s4 == cfg.portfolio.score.unknown_sector


def test_upcoming_dividends_merges_sources():
    pf = pf_file(dividends=[{"ticker": "BBRI.JK", "ex_date": "2026-12-20", "currency": "IDR",
                             "amount_per_share": 135}])
    ev = [CorporateEvent("AAPL", "ex_dividend", date(2026, 12, 10), "yfinance", AS_OF),
          CorporateEvent("MSFT", "ex_dividend", date(2026, 12, 10), "yfinance", AS_OF),  # tidak dimiliki
          CorporateEvent("AAPL", "earnings", date(2026, 12, 11), "yfinance", AS_OF)]
    out = pfm.upcoming_dividends(pf, date(2026, 11, 28), 30, ev)
    assert [(r["ticker"], r["ex_date"]) for r in out] == [("AAPL", date(2026, 12, 10)), ("BBRI.JK", date(2026, 12, 20))]
    # jendela 13 hari (s/d 11 Des): AAPL masuk, BBRI (20 Des) tidak
    assert [r["ticker"] for r in pfm.upcoming_dividends(pf, date(2026, 11, 28), 13, ev)] == ["AAPL"]
