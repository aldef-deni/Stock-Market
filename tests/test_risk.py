"""Risk check: kasus PASS dan SEMUA kasus yang wajib BLOCK."""

from datetime import date, datetime, timezone

import pytest

from aldef.core.models import DataPoint, Freshness, RiskVerdict, Source
from aldef.modules.risk import ExposurePosition, RiskInput, evaluate_buy, evaluate_exit

UTC = timezone.utc
TODAY = date(2026, 11, 30)
FX = DataPoint(name="USDIDR", value=16_000.0, source=Source(provider="fakefx", as_of=datetime(2026, 11, 30, tzinfo=UTC)))
FX_STALE = DataPoint(name="USDIDR", value=16_000.0, freshness=Freshness.STALE,
                     source=Source(provider="fakefx", as_of=datetime(2026, 11, 1, tzinfo=UTC)))


def with_rules(cfg, **kw):
    return cfg.risk.model_copy(update={"rules": cfg.risk.rules.model_copy(update=kw)})


def with_capital(cfg, **kw):
    return cfg.risk.model_copy(update={"capital": cfg.risk.capital.model_copy(update=kw)})


def idx_input(**kw):
    base = dict(market="IDX", ticker="BBRI.JK", currency="IDR", entry=4500, stop_loss=4300, target=5000,
                today=TODAY, regime="RISK_ON", sector="Financial Services", earnings_dates=[],
                suspended=False, usdidr=FX, reference_price=4480)
    base.update(kw)
    return RiskInput(**base)


def us_input(**kw):
    base = dict(market="NASDAQ", ticker="AAPL", currency="USD", entry=200.0, stop_loss=190.0, target=230.0,
                today=TODAY, regime="RISK_ON", sector="Technology", earnings_dates=[date(2027, 1, 29)],
                suspended=False, usdidr=FX)
    base.update(kw)
    return RiskInput(**base)


def failed(res):
    return {r.rule for r in res.rules if not r.passed}


# --- PASS ----------------------------------------------------------------------------
def test_idx_pass(cfg):
    res = evaluate_buy(idx_input(), cfg.risk)
    assert res.verdict == RiskVerdict.PASS, [(r.rule, r.value, r.threshold, r.message) for r in res.reasons]
    assert res.unit == "lot" and res.quantity == 44 and res.shares == 4_400  # dibatasi 20% modal
    assert res.max_loss == 4_400 * 200 == 880_000
    assert res.max_loss_idr == 880_000
    assert res.reward_risk == 2.5
    assert res.reasons == []


def test_us_pass_with_idr_conversion(cfg):
    res = evaluate_buy(us_input(), cfg.risk)
    assert res.verdict == RiskVerdict.PASS, [(r.rule, r.value, r.threshold) for r in res.reasons]
    assert res.unit == "share" and res.quantity == 10  # $100 / $10
    assert res.max_loss == 100.0
    assert res.max_loss_idr == 1_600_000.0
    assert res.reward_risk == 3.0


def test_us_pass_without_fx_max_loss_idr_none(cfg):
    res = evaluate_buy(us_input(usdidr=None), cfg.risk)
    assert res.verdict == RiskVerdict.PASS  # mode per_currency tidak butuh kurs
    assert res.max_loss_idr is None


def test_levels_rounded_to_tick(cfg):
    res = evaluate_buy(idx_input(entry=4503, stop_loss=4307.5, target=5013), cfg.risk)
    assert (res.entry, res.stop_loss, res.target) == (4500, 4300, 5000)


def test_unknown_earnings_does_not_block_by_default(cfg):
    res = evaluate_buy(idx_input(earnings_dates=None), cfg.risk)
    assert res.verdict == RiskVerdict.PASS
    rule = next(r for r in res.rules if r.rule == "no_earnings_soon")
    assert "missing" in rule.message


# --- BLOCK ---------------------------------------------------------------------------
BLOCK_CASES = [
    ("stale_data", dict(data_freshness=Freshness.STALE), "data_fresh"),
    ("missing_data", dict(data_freshness=Freshness.MISSING), "data_fresh"),
    ("risk_off", dict(regime="RISK_OFF"), "regime_allowed"),
    ("regime_unknown", dict(regime=None), "regime_allowed"),
    ("suspended", dict(suspended=True), "not_suspended"),
    ("earnings_in_3_days", dict(earnings_dates=[date(2026, 12, 3)]), "no_earnings_soon"),
    ("earnings_today", dict(earnings_dates=[TODAY]), "no_earnings_soon"),
    ("no_stop_loss", dict(stop_loss=None), "stop_loss_present"),
    ("no_target", dict(target=None), "target_present"),
    ("stop_above_entry", dict(stop_loss=4600), "levels_ordered"),
    ("target_below_entry", dict(target=4400), "levels_ordered"),
    ("low_reward_risk", dict(target=4700), "reward_risk_min"),
    ("below_min_price", dict(entry=40, stop_loss=36, target=50, reference_price=40), "entry_min_price"),
    ("outside_ara", dict(reference_price=3000), "entry_within_auto_rejection"),
    ("outside_arb", dict(reference_price=6000), "entry_within_auto_rejection"),
    ("existing_position", dict(positions=[ExposurePosition("BBRI.JK", "IDX", "IDR", 5_000_000, "Financial Services")]),
     "no_existing_position"),
    ("max_positions", dict(positions=[ExposurePosition(f"X{i}.JK", "IDX", "IDR", 1_000_000, f"S{i}") for i in range(5)]),
     "max_open_positions"),
    ("sector_exposure", dict(positions=[ExposurePosition("BMRI.JK", "IDX", "IDR", 10_000_000, "Financial Services")]),
     "sector_exposure_max"),
    ("market_exposure", dict(positions=[ExposurePosition("TLKM.JK", "IDX", "IDR", 25_000_000, "Comm"),
                                        ExposurePosition("ASII.JK", "IDX", "IDR", 20_000_000, "Industrials")]),
     "market_exposure_max"),
    ("no_sector_info", dict(sector=None), "sector_exposure_max"),
]


@pytest.mark.parametrize("name,overrides,rule", BLOCK_CASES, ids=[c[0] for c in BLOCK_CASES])
def test_idx_block_cases(cfg, name, overrides, rule):
    res = evaluate_buy(idx_input(**overrides), cfg.risk)
    assert res.verdict == RiskVerdict.BLOCK
    assert rule in failed(res), failed(res)
    blocked = next(r for r in res.rules if r.rule == rule)
    assert blocked.message  # alasan selalu ada


def test_block_less_than_one_lot(cfg):
    risk = with_capital(cfg, per_currency=cfg.risk.capital.per_currency.model_copy(update={"IDR": 1_000_000}))
    res = evaluate_buy(idx_input(), risk)
    assert res.verdict == RiskVerdict.BLOCK and "quantity_min" in failed(res)
    assert res.quantity == 0


def test_block_unknown_earnings_when_configured(cfg):
    res = evaluate_buy(idx_input(earnings_dates=None), with_rules(cfg, earnings_unknown_blocks=True))
    assert res.verdict == RiskVerdict.BLOCK and "no_earnings_soon" in failed(res)


def test_regime_block_can_be_disabled(cfg):
    res = evaluate_buy(idx_input(regime="RISK_OFF"), with_rules(cfg, block_on_regime=[]))
    assert "regime_allowed" not in failed(res)


def test_block_total_idr_mode_with_stale_fx(cfg):
    risk = with_capital(cfg, mode="total_idr", total_idr=250_000_000)
    res = evaluate_buy(us_input(usdidr=FX_STALE), risk)
    assert res.verdict == RiskVerdict.BLOCK
    assert "capital_available" in failed(res)


def test_total_idr_mode_converts_capital(cfg):
    risk = with_capital(cfg, mode="total_idr", total_idr=320_000_000)  # 50% = 160jt IDR = $10.000
    res = evaluate_buy(us_input(), risk)
    assert res.capital == pytest.approx(10_000)
    assert res.verdict == RiskVerdict.PASS, failed(res)


def test_us_exposure_ignores_idr_pool_in_per_currency_mode(cfg):
    pos = [ExposurePosition("BBCA.JK", "IDX", "IDR", 50_000_000, "Technology")]
    res = evaluate_buy(us_input(positions=pos), cfg.risk)
    assert "sector_exposure_max" not in failed(res)


def test_stop_beyond_arb_blocks_when_enforced(cfg):
    idx = cfg.risk.markets["IDX"].model_copy(update={"enforce_stop_within_arb": True})
    risk = cfg.risk.model_copy(update={"markets": {**cfg.risk.markets, "IDX": idx}})
    res = evaluate_buy(idx_input(stop_loss=3500, target=7000), risk)  # stop -22% > ARB 15%
    assert "stop_within_one_day_arb" in failed(res)


def test_every_rule_has_value_and_threshold_recorded(cfg):
    res = evaluate_buy(idx_input(), cfg.risk)
    for r in res.rules:
        assert r.rule and r.op is not None


# --- exit ----------------------------------------------------------------------------
def test_exit_pass_and_block(cfg):
    assert evaluate_exit(idx_input(), cfg.risk).verdict == RiskVerdict.PASS
    res = evaluate_exit(idx_input(data_freshness=Freshness.STALE), cfg.risk)
    assert res.verdict == RiskVerdict.BLOCK and failed(res) == {"data_fresh"}
