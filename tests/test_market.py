"""Modul market: regime risk-on/neutral/risk-off/unknown."""

from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from aldef.core.marketdata import Bars
from aldef.core.models import DataPoint, Freshness, Source
from aldef.modules.market import Regime, assess_regime, required_symbols

UTC = timezone.utc
AS_OF = datetime(2026, 11, 27, 21, 0, tzinfo=UTC)


def frame(values) -> pd.DataFrame:
    values = np.asarray(values, dtype=float)
    idx = pd.bdate_range("2025-09-01", periods=len(values))
    return pd.DataFrame({"open": values, "high": values * 1.01, "low": values * 0.99,
                         "close": values, "volume": 1e6}, index=idx)


def bars(sym, values, freshness=Freshness.OK, market="NYSE"):
    return Bars(sym, market, "fake", frame(values), AS_OF, AS_OF, freshness, 0, "")


UP = np.linspace(100, 160, 260)
DOWN = np.linspace(160, 100, 260)
FLAT_TNX = np.full(260, 4.2)


def us_bars(index=UP, vix=15.0, tnx=FLAT_TNX, primary_fresh=Freshness.OK):
    return {
        "^IXIC": bars("^IXIC", index, primary_fresh),
        "^GSPC": bars("^GSPC", index),
        "^VIX": bars("^VIX", np.full(260, vix)),
        "^TNX": bars("^TNX", tnx),
    }


def test_required_symbols(cfg):
    assert required_symbols("NASDAQ", cfg.market) == ["^IXIC", "^GSPC", "^VIX", "^TNX"]
    assert required_symbols("IDX", cfg.market) == ["^JKSE", "^VIX"]


def test_uptrend_calm_is_risk_on(cfg):
    r = assess_regime("NASDAQ", cfg.market, us_bars())
    assert r.regime == Regime.RISK_ON
    assert r.score == 100.0
    assert not r.rules_failed
    assert r.as_of == AS_OF and r.sources


def test_downtrend_is_risk_off(cfg):
    r = assess_regime("NASDAQ", cfg.market, us_bars(index=DOWN, vix=24))
    assert r.regime == Regime.RISK_OFF
    failed = {x.rule for x in r.rules_failed}
    assert {"^IXIC_above_ma50", "^IXIC_above_ma200", "vix_calm"} <= failed


def test_high_vix_forces_risk_off(cfg):
    r = assess_regime("NASDAQ", cfg.market, us_bars(vix=35))
    assert r.regime == Regime.RISK_OFF
    assert "VIX" in r.reason
    assert r.score > cfg.market.thresholds.risk_off_max_score  # skor tinggi tapi tetap dipaksa off


def test_yield_spike_fails_rule(cfg):
    tnx = np.concatenate([np.full(240, 4.0), np.linspace(4.0, 4.8, 20)])  # +80 bps
    r = assess_regime("NASDAQ", cfg.market, us_bars(tnx=tnx))
    rule = next(x for x in r.rules if x.rule == "us10y_rise_limited")
    assert not rule.passed and rule.value == pytest.approx(80, abs=5)


def test_stale_primary_index_is_unknown(cfg):
    r = assess_regime("NASDAQ", cfg.market, us_bars(primary_fresh=Freshness.STALE))
    assert r.regime == Regime.UNKNOWN
    assert all(not x.passed for x in r.rules if x.rule.startswith("^IXIC"))


def test_missing_vix_fails_rules_without_crash(cfg):
    b = us_bars()
    del b["^VIX"]
    r = assess_regime("NASDAQ", cfg.market, b)
    vix_rules = [x for x in r.rules if x.rule.startswith("vix")]
    assert vix_rules and all(not x.passed for x in vix_rules)


def test_short_history_ma200_missing(cfg):
    b = us_bars(index=np.linspace(100, 120, 120))
    r = assess_regime("NASDAQ", cfg.market, b)
    rule = next(x for x in r.rules if x.rule == "^IXIC_above_ma200")
    assert not rule.passed and "missing" in rule.message


def _fx(values, fresh=Freshness.OK):
    s = pd.Series(values, index=pd.bdate_range("2026-09-01", periods=len(values)), dtype=float)
    dp = DataPoint(name="USDIDR", value=float(s.iloc[-1]), source=Source(provider="fakefx", as_of=AS_OF),
                   freshness=fresh)
    return s, dp


def idx_bars(index=UP, vix=15.0):
    return {"^JKSE": bars("^JKSE", index, market="IDX"), "^VIX": bars("^VIX", np.full(260, vix))}


def test_idx_rupiah_weakening_fails_rule(cfg):
    fx = _fx(np.concatenate([np.full(30, 16000.0), np.linspace(16000, 16900, 21)]))  # +5.6%
    r = assess_regime("IDX", cfg.market, idx_bars(), fx)
    rule = next(x for x in r.rules if x.rule == "usdidr_rise_limited")
    assert not rule.passed and rule.value == pytest.approx(5.625, abs=0.01)


def test_idx_stable_rupiah_risk_on(cfg):
    r = assess_regime("IDX", cfg.market, idx_bars(), _fx(np.full(50, 16000.0)))
    assert r.regime == Regime.RISK_ON


def test_idx_stale_fx_fails_rule(cfg):
    r = assess_regime("IDX", cfg.market, idx_bars(), _fx(np.full(50, 16000.0), Freshness.STALE))
    rule = next(x for x in r.rules if x.rule == "usdidr_rise_limited")
    assert not rule.passed
