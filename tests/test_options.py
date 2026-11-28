"""Analisa opsi: pemilihan jatuh tempo & strike, rumus kredit/debit, max profit/loss, breakeven, aturan."""

import math
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from aldef.core.config import OptionsConfig
from aldef.modules import options as om

UTC = timezone.utc
TODAY = date(2026, 11, 30)
EXP = TODAY + timedelta(days=35)


def bs(spot, k, iv, t, kind):
    """Black-Scholes r=0 (hanya untuk membuat chain sintetis yang konsisten)."""
    s = iv * math.sqrt(t)
    d1 = (math.log(spot / k) + s * s / 2) / s
    d2 = d1 - s
    if kind == "call":
        return spot * om.norm_cdf(d1) - k * om.norm_cdf(d2)
    return k * om.norm_cdf(-d2) - spot * om.norm_cdf(-d1)


def chain(spot=100.0, iv=0.30, oi=500, spread=0.04, step=2.5, expiry=EXP, ticker="X", volume=10):
    t = (expiry - TODAY).days / 365
    strikes = [round(60 + i * step, 2) for i in range(int(80 / step) + 1)]

    def side(kind):
        rows = []
        for k in strikes:
            p = max(bs(spot, k, iv, t, kind), 0.01)
            rows.append({"contractSymbol": f"{ticker}{kind[0].upper()}{k}", "strike": k, "lastPrice": p,
                         "bid": round(p * (1 - spread / 2), 2), "ask": round(p * (1 + spread / 2) + 0.01, 2),
                         "impliedVolatility": iv, "openInterest": oi, "volume": volume})
        return pd.DataFrame(rows)

    return om.OptionChain(ticker, expiry, side("call"), side("put"), datetime(2026, 11, 30, 20, tzinfo=UTC),
                          "fake", [expiry])


CFG = OptionsConfig()


def by_name(a):
    return {s.name: s for s in a.strategies}


def test_default_thresholds_reject_thin_credit():
    """Strike jual jauh (1σ) dengan IV rendah → kredit tipis → strategi kredit tidak layak."""
    cfg = CFG.model_copy(update={"short_strike_sd": 1.0})
    s = by_name(om.analyze(chain(iv=0.2), 100.0, TODAY, cfg, earnings_dates=[], bearish_level="WASPADA"))
    assert not s["bear_call_spread"].feasible and not s["iron_condor"].feasible
    assert "opt_credit_to_width" in {r.rule for r in s["bear_call_spread"].rules if not r.passed}


def test_expected_move_and_strike_selection():
    a = om.analyze(chain(), 100.0, TODAY, CFG, earnings_dates=[], bearish_level="WASPADA")
    assert a.dte == 35 and a.iv_atm == pytest.approx(0.30)
    assert a.expected_move == pytest.approx(100 * 0.30 * math.sqrt(35 / 365), rel=1e-3)
    s = by_name(a)
    bcs = s["bear_call_spread"]
    short, long_ = bcs.legs
    assert short.side == "jual" and short.kind == "call" and short.strike >= 100 + CFG.short_strike_sd * a.expected_move
    assert long_.strike > short.strike and long_.strike - short.strike == pytest.approx(5.0)
    ic = s["iron_condor"]
    assert [(l.side, l.kind) for l in ic.legs] == [("beli", "put"), ("jual", "put"), ("jual", "call"), ("beli", "call")]
    assert ic.legs[1].strike <= 100 - CFG.short_strike_sd * a.expected_move and ic.legs[2].strike == short.strike
    bps = s["bear_put_spread"]
    assert bps.legs[0].strike == 100 and bps.legs[1].strike == 95


def test_credit_debit_math():
    a = om.analyze(chain(), 100.0, TODAY, CFG, earnings_dates=[], bearish_level="WASPADA")
    s = by_name(a)
    bcs = s["bear_call_spread"]
    sh, lg = bcs.legs
    credit = round(sh.bid - lg.ask, 4)
    assert bcs.net == pytest.approx(credit)
    assert bcs.max_profit == pytest.approx(credit * 100)
    assert bcs.max_loss == pytest.approx((lg.strike - sh.strike - credit) * 100)
    assert bcs.breakevens == [pytest.approx(sh.strike + credit)]
    assert 50 < bcs.pop < 100       # strike jual di luar 1σ → peluang profit > 50%
    bps = s["bear_put_spread"]
    lg, sh = bps.legs
    debit = round(lg.ask - sh.bid, 4)
    assert bps.max_loss == pytest.approx(debit * 100)
    assert bps.max_profit == pytest.approx((lg.strike - sh.strike - debit) * 100)
    assert bps.breakevens == [pytest.approx(lg.strike - debit)] and bps.pop < 50
    ic = s["iron_condor"]
    lo, hi = ic.breakevens
    assert lo < 100 < hi and ic.max_loss + ic.max_profit == pytest.approx(ic.width * 100)
    assert 0 < ic.pop < 100


def test_feasible_when_all_rules_pass():
    s = by_name(om.analyze(chain(), 100.0, TODAY, CFG, earnings_dates=[], bearish_level="WASPADA"))
    assert s["bear_call_spread"].feasible and s["iron_condor"].feasible and s["bear_put_spread"].feasible
    assert s["bear_call_spread"].score == 100


def test_rules_fail_on_illiquid_earnings_and_context():
    cfg = CFG.model_copy(update={"min_credit_to_width": 0.05})
    a = om.analyze(chain(oi=5, volume=5), 100.0, TODAY, cfg, earnings_dates=[TODAY + timedelta(days=10)],
                   bearish_level="BEARISH")
    s = by_name(a)
    failed = {r.rule for r in s["iron_condor"].rules if not r.passed}
    assert {"opt_min_liquidity", "opt_no_earnings_before_expiry", "opt_neutral_context"} <= failed
    assert not any(x.feasible for x in a.strategies)
    aman = by_name(om.analyze(chain(), 100.0, TODAY, cfg, earnings_dates=[], bearish_level="AMAN"))
    assert not aman["bear_call_spread"].feasible  # pandangan bearish tidak didukung
    assert aman["iron_condor"].feasible


def test_unknown_earnings_and_level_are_not_counted():
    cfg = CFG.model_copy(update={"min_credit_to_width": 0.05})
    s = by_name(om.analyze(chain(), 100.0, TODAY, cfg, earnings_dates=None, bearish_level=None))
    r = next(x for x in s["iron_condor"].rules if x.rule == "opt_no_earnings_before_expiry")
    assert r.value is None and "[data missing/stale]" not in r.message
    assert s["iron_condor"].feasible


def test_choose_expiry_and_missing_data():
    exps = [TODAY + timedelta(days=d) for d in (3, 17, 31, 38, 80)]
    assert om.choose_expiry(exps, TODAY, CFG) == TODAY + timedelta(days=38) or \
        om.choose_expiry(exps, TODAY, CFG) == TODAY + timedelta(days=31)
    assert om.choose_expiry(exps, TODAY, CFG) == min((e for e in exps if 21 <= (e - TODAY).days <= 60),
                                                     key=lambda e: abs((e - TODAY).days - 35))
    assert om.choose_expiry([TODAY + timedelta(days=5)], TODAY, CFG) is None
    none = om.analyze(om.OptionChain("X", None, None, None, None, "fake", [TODAY + timedelta(days=5)]),
                      100.0, TODAY, CFG)
    assert none.strategies == [] and "jatuh tempo" in none.note
    assert om.analyze(None, 100.0, TODAY, CFG).note


def test_liquidity_uses_volume_when_yahoo_reports_zero_oi():
    s = by_name(om.analyze(chain(oi=0, volume=4000), 100.0, TODAY, CFG, earnings_dates=[], bearish_level="WASPADA"))
    r = next(x for x in s["bear_call_spread"].rules if x.rule == "opt_min_liquidity")
    assert r.passed and r.value == 4000


def test_monthly_expiry_preferred():
    exps = [date(2026, 12, 31), date(2027, 1, 15), date(2027, 2, 19)]
    assert om.is_monthly(date(2027, 1, 15)) and not om.is_monthly(date(2026, 12, 31))
    assert om.is_monthly(date(2025, 4, 17), [date(2025, 4, 17)])    # Good Friday 2025-04-18 → Kamis
    assert om.choose_expiry(exps, date(2026, 11, 28), CFG) == date(2027, 1, 15)
    no_pref = CFG.model_copy(update={"prefer_monthly": False})
    assert om.choose_expiry(exps, date(2026, 11, 28), no_pref) == date(2026, 12, 31)


def test_normalize_chain_drops_bad_quotes():
    df = pd.DataFrame({"contractSymbol": ["A", "B"], "strike": [100, 105], "lastPrice": [1, 1], "bid": [0, 1.2],
                       "ask": [0, 1.3], "impliedVolatility": [0.00001, 0.3], "openInterest": [None, 10],
                       "volume": [1, 1]})
    n = om.normalize_chain(df)
    assert list(n.columns) == list(om.CHAIN_COLUMNS)
    assert pd.isna(n.loc[0, "bid"]) and pd.isna(n.loc[0, "iv"]) and n.loc[1, "iv"] == 0.3


def test_prob_below():
    assert om.prob_below(100, 100, 0.3, 0.1) == pytest.approx(om.norm_cdf(0.3 * math.sqrt(0.1) / 2))
    assert om.prob_below(100, 1e9, 0.3, 0.1) == pytest.approx(1.0)
    assert om.prob_below(100, 0, 0.3, 0.1) == 0.0


def test_config_validation():
    with pytest.raises(ValueError):
        OptionsConfig(min_dte=40, target_dte=35, max_dte=60)
