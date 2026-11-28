"""Indikator teknikal: dibandingkan dengan contoh hitungan manual & implementasi referensi."""

import math

import numpy as np
import pandas as pd
import pytest

from aldef.modules import indicators as ind

# Data contoh klasik RSI(14) Wilder (tabel StockCharts "RSI calculation").
# Tabel StockCharts menampilkan 70.53, 66.32, ... karena nilai antaranya dibulatkan.
# Hitungan eksak: avg gain 14 hari pertama = 3.34/14 = 0.238571, avg loss = 1.40/14 = 0.1
# → RSI = 100 - 100/(1 + 2.385714) = 70.46.
RSI_CLOSES = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03,
              45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]
RSI_EXPECTED = [70.46, 66.25, 66.48, 69.35, 66.29, 57.92]  # mulai bar ke-15


def ref_rsi(closes, n=14):
    """Implementasi referensi loop eksplisit (rumus Wilder)."""
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    out = [100 - 100 / (1 + ag / al)]
    for g, l in zip(gains[n:], losses[n:]):
        ag = (ag * (n - 1) + g) / n
        al = (al * (n - 1) + l) / n
        out.append(100 - 100 / (1 + ag / al))
    return out


def test_rsi_matches_wilder_example():
    r = ind.rsi(pd.Series(RSI_CLOSES), 14)
    assert r.iloc[:14].isna().all()  # tidak ada nilai sebelum cukup data
    got = r.iloc[14:].round(2).tolist()
    assert got == pytest.approx(RSI_EXPECTED, abs=0.02)


def test_rsi_matches_reference_on_random_walk():
    rng = np.random.default_rng(7)
    closes = list(100 + np.cumsum(rng.normal(0, 1, 300)))
    r = ind.rsi(pd.Series(closes), 14).dropna().tolist()
    assert r == pytest.approx(ref_rsi(closes, 14), rel=1e-9)


def test_rsi_extremes():
    assert ind.rsi(pd.Series(range(1, 40), dtype=float)).iloc[-1] == 100.0
    assert ind.rsi(pd.Series(range(40, 1, -1), dtype=float)).iloc[-1] == pytest.approx(0.0)
    assert ind.rsi(pd.Series([10.0] * 30)).iloc[-1] == 50.0


def test_sma():
    s = ind.sma(pd.Series([1, 2, 3, 4, 5], dtype=float), 3)
    assert s.isna().tolist()[:2] == [True, True]
    assert s.iloc[2:].tolist() == [2.0, 3.0, 4.0]


def test_ema_seeded_with_sma_and_recursive():
    s = pd.Series([1, 2, 3, 4, 5, 6], dtype=float)
    e = ind.ema(s, 3)  # alpha 0.5, seed SMA(1,2,3)=2
    assert math.isnan(e.iloc[1])
    assert e.iloc[2:].tolist() == [2.0, 3.0, 4.0, 5.0]


def test_ema_short_series_all_nan():
    assert ind.ema(pd.Series([1.0, 2.0]), 5).isna().all()


def test_macd_zero_on_flat_series():
    m = ind.macd(pd.Series([50.0] * 60))
    assert m.macd.dropna().abs().max() == pytest.approx(0)
    assert m.hist.dropna().abs().max() == pytest.approx(0)
    assert m.signal.notna().sum() == 60 - 26 - 9 + 2


def test_macd_positive_in_uptrend():
    m = ind.macd(pd.Series(np.linspace(10, 50, 100)))
    assert m.macd.iloc[-1] > 0


def _ohlc(rows):
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], dtype=float)


def test_true_range_uses_gaps():
    df = _ohlc([[10, 11, 9, 10, 0], [12, 13, 12, 12.5, 0], [9, 9.5, 8, 9, 0]])
    tr = ind.true_range(df).tolist()
    assert tr == [2.0, 3.0, 4.5]  # bar2: max(1, |13-10|, |12-10|)=3; bar3: max(1.5, 3, 4.5)=4.5


def test_atr_wilder():
    df = _ohlc([[10, 11, 9, 10, 0], [12, 13, 12, 12.5, 0], [9, 9.5, 8, 9, 0], [9, 10, 9, 9.5, 0]])
    a = ind.atr(df, 3)
    assert math.isnan(a.iloc[1])
    assert a.iloc[2] == pytest.approx((2 + 3 + 4.5) / 3)
    assert a.iloc[3] == pytest.approx(a.iloc[2] + (1.0 - a.iloc[2]) / 3)  # TR bar4 = max(1, 1, 0.5) = 1


def test_atr_constant_range():
    df = _ohlc([[100, 102, 98, 100, 0]] * 30)
    assert ind.atr(df, 14).iloc[-1] == pytest.approx(4.0)


def test_relative_volume_excludes_today():
    v = pd.Series([100.0] * 20 + [300.0])
    rv = ind.relative_volume(v, 20)
    assert rv.iloc[-1] == pytest.approx(3.0)
    assert rv.iloc[:20].isna().all()


def test_prior_high_excludes_today():
    h = pd.Series([1, 5, 3, 2, 10], dtype=float)
    ph = ind.prior_high(h, 3)
    assert ph.iloc[-1] == 5.0  # max(5,3,2), bar 10 tidak ikut


def test_avg_value_traded():
    df = _ohlc([[0, 0, 0, 10, 100], [0, 0, 0, 20, 100]])
    assert ind.avg_value_traded(df, 2).iloc[-1] == 1500.0


def test_swing_levels():
    highs = [5, 6, 7, 10, 7, 6, 5, 6, 7, 8, 7, 6, 5]
    lows = [h - 2 for h in highs]
    lows[6] = 1  # swing low jelas
    df = _ohlc([[h, h, l, h, 0] for h, l in zip(highs, lows)])
    lv = ind.swing_levels(df, lookback=50, window=3)
    assert 10.0 in lv.resistances
    assert 1.0 in lv.supports
    assert lv.nearest_resistance(8.5) == 10.0
    assert lv.nearest_support(4.0) == 1.0
    assert lv.nearest_resistance(11) is None
