"""Modul trading: setup breakout_volume & pullback_ema, termasuk kasus yang TIDAK boleh triggered."""

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from aldef.core.marketdata import Bars
from aldef.core.models import Freshness
from aldef.modules import trading
from tests.fakes import make_bars

UTC = timezone.utc
AS_OF = datetime(2026, 11, 27, 21, 0, tzinfo=UTC)


def bars_of(df, freshness=Freshness.OK, ticker="TEST", market="NASDAQ"):
    return Bars(ticker, market, "fake", df, AS_OF, AS_OF, freshness, 0, "")


def breakout_frame(volume_mult=3.0, jump=1.04, price=100.0, volume=1_000_000):
    df = make_bars("XNYS", date(2025, 6, 2), date(2026, 11, 27), start_price=price,
                   drift=0.0008, vol=0.008, volume=volume, seed=3).copy()
    prior_max = df["high"].iloc[-21:-1].max()
    last = df.index[-1]
    close = prior_max * jump
    df.loc[last, ["open", "close"]] = [df["close"].iloc[-2], close]
    df.loc[last, "high"] = close * 1.003
    df.loc[last, "low"] = df["close"].iloc[-2] * 0.998
    df.loc[last, "volume"] = volume * volume_mult
    return df


def rules_by_name(sig):
    return {r.rule: r for r in sig.rules}


@pytest.fixture()
def setups(cfg):
    return cfg.setups.setups


def test_breakout_triggers(setups):
    sig = trading.evaluate_setup("breakout_volume", setups["breakout_volume"], bars_of(breakout_frame()), "USD")
    failed = [(r.rule, r.value, r.threshold) for r in sig.rules_failed]
    assert sig.triggered, failed
    assert sig.score == 100.0
    r = rules_by_name(sig)
    assert r["volume_ratio_min"].value == pytest.approx(3.0)
    assert r["volume_ratio_min"].threshold == 1.5
    # Level: SL = entry - 2*ATR, target = entry + 2.5R
    atr_v = sig.indicators["atr"]
    assert sig.stop_loss == pytest.approx(sig.entry - 2 * atr_v)
    assert sig.target == pytest.approx(sig.entry + 2.5 * (sig.entry - sig.stop_loss))
    assert all(x.source == "fake" and x.as_of == AS_OF for x in sig.rules)


def test_breakout_low_volume_not_triggered(setups):
    sig = trading.evaluate_setup("breakout_volume", setups["breakout_volume"],
                                 bars_of(breakout_frame(volume_mult=1.2)), "USD")
    assert not sig.triggered
    assert [r.rule for r in sig.rules_failed] == ["volume_ratio_min"]
    assert 0 < sig.score < 100


def test_breakout_no_breakout(setups):
    sig = trading.evaluate_setup("breakout_volume", setups["breakout_volume"],
                                 bars_of(breakout_frame(jump=0.97)), "USD")
    assert not sig.triggered
    assert "close_above_prior_high" in [r.rule for r in sig.rules_failed]


def test_stale_data_never_triggers(setups):
    sig = trading.evaluate_setup("breakout_volume", setups["breakout_volume"],
                                 bars_of(breakout_frame(), Freshness.STALE), "USD")
    assert not sig.triggered
    assert [r.rule for r in sig.rules_failed] == ["data_fresh"]


def test_illiquid_idx_not_triggered(setups):
    # harga 100 x volume 3jt = 300jt IDR/hari << 5 miliar
    sig = trading.evaluate_setup("breakout_volume", setups["breakout_volume"],
                                 bars_of(breakout_frame(price=100), market="IDX"), "IDR")
    assert "liquidity_min" in [r.rule for r in sig.rules_failed]


def test_short_history_fails_cleanly(setups):
    df = breakout_frame().iloc[-15:]
    for name in ("breakout_volume", "pullback_ema"):
        sig = trading.evaluate_setup(name, setups[name], bars_of(df), "USD")
        assert not sig.triggered
        assert "enough_history" in [r.rule for r in sig.rules_failed]


def test_empty_bars_fail_cleanly(setups):
    empty = make_bars("XNYS", date(2026, 11, 28), date(2026, 11, 29))  # weekend → kosong
    sig = trading.evaluate_setup("breakout_volume", setups["breakout_volume"],
                                 bars_of(empty, Freshness.MISSING), "USD")
    assert not sig.triggered and sig.entry is None and sig.stop_loss is None


def pullback_frame():
    """Tren naik panjang, lalu koreksi ringan ke EMA20 dan mulai memantul."""
    n = 320
    idx = pd.DatetimeIndex(pd.bdate_range("2025-08-01", periods=n))
    trend = 100 * np.exp(np.linspace(0, 0.6, n))
    wave = 1 + 0.035 * np.sin(np.linspace(0, 22 * np.pi, n))
    close = trend * wave
    df = pd.DataFrame({"open": close * 0.998, "high": close * 1.01, "low": close * 0.99,
                       "close": close, "volume": 1_000_000.0}, index=idx)
    return df


def test_pullback_rules_evaluated_with_values(setups):
    sig = trading.evaluate_setup("pullback_ema", setups["pullback_ema"], bars_of(pullback_frame()), "USD")
    r = rules_by_name(sig)
    assert set(r) == {"data_fresh", "enough_history", "trend_up", "close_above_trend_ema", "near_fast_ema",
                      "rsi_range", "macd_hist_rising", "liquidity_min", "atr_available"}
    assert r["trend_up"].passed  # EMA50 > EMA200 pada tren naik
    assert r["rsi_range"].threshold == (40, 60)
    assert all(v is not None for k, v in sig.indicators.items())


def test_pullback_finds_trigger_somewhere_in_trend(setups):
    """Pada gelombang tren naik, setidaknya satu titik harus memenuhi semua aturan pullback."""
    df = pullback_frame()
    hits = 0
    for end in range(260, len(df)):
        sig = trading.evaluate_setup("pullback_ema", setups["pullback_ema"], bars_of(df.iloc[:end]), "USD")
        hits += sig.triggered
    assert hits > 0


def test_best_signal_prefers_triggered(setups):
    bars = bars_of(breakout_frame())
    sigs = trading.evaluate(bars, "USD", setups)
    best = trading.best_signal(sigs)
    assert best.setup == "breakout_volume" and best.triggered
    assert trading.best_signal([]) is None


def test_gate_failure_zeroes_score(setups):
    sig = trading.evaluate_setup("breakout_volume", setups["breakout_volume"],
                                 bars_of(breakout_frame(), Freshness.STALE), "USD")
    assert sig.score == 0.0


def test_score_counts_only_signal_rules(setups):
    # tanpa breakout & volume rendah: 2 dari 4 aturan sinyal lulus → 50, bukan 75
    sig = trading.evaluate_setup("breakout_volume", setups["breakout_volume"],
                                 bars_of(breakout_frame(volume_mult=1.0, jump=0.97)), "USD")
    failed = {r.rule for r in sig.rules_failed}
    assert failed == {"close_above_prior_high", "volume_ratio_min"}
    assert sig.score == 50.0
