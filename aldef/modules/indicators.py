"""Indikator teknikal — ditulis sendiri (pandas murni) supaya rumusnya transparan & bisa dites.

Konvensi:
- Input: Series/DataFrame OHLCV terurut naik (lihat providers.base).
- Nilai awal yang belum cukup data = NaN (tidak diisi).
- RSI & ATR memakai smoothing Wilder (alpha = 1/n), sesuai definisi aslinya.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    """EMA standar (alpha = 2/(n+1)), di-seed dengan SMA n bar pertama."""
    out = pd.Series(np.nan, index=s.index, dtype=float)
    if len(s) < n:
        return out
    alpha = 2.0 / (n + 1)
    values = s.to_numpy(dtype=float)
    prev = values[:n].mean()
    out.iloc[n - 1] = prev
    for i in range(n, len(values)):
        prev = alpha * values[i] + (1 - alpha) * prev
        out.iloc[i] = prev
    return out


def _wilder(s: pd.Series, n: int) -> pd.Series:
    """Smoothing Wilder: seed = rata-rata n nilai pertama, lalu prev + (x - prev)/n."""
    out = pd.Series(np.nan, index=s.index, dtype=float)
    values = s.to_numpy(dtype=float)
    valid = ~np.isnan(values)
    if valid.sum() < n:
        return out
    start = int(np.argmax(valid))  # indeks nilai valid pertama
    if start + n > len(values):
        return out
    prev = values[start:start + n].mean()
    out.iloc[start + n - 1] = prev
    for i in range(start + n, len(values)):
        prev = prev + (values[i] - prev) / n
        out.iloc[i] = prev
    return out


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = _wilder(gain, n)
    avg_loss = _wilder(loss, n)
    rs = avg_gain / avg_loss
    out = 100 - 100 / (1 + rs)
    out = out.where(avg_loss != 0, 100.0)                       # tidak ada loss → 100
    out = out.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)  # datar sempurna → 50
    return out.where(avg_gain.notna())


@dataclass
class MACD:
    macd: pd.Series
    signal: pd.Series
    hist: pd.Series


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> MACD:
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line.dropna(), signal).reindex(close.index)
    return MACD(line, sig, line - sig)


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev_close).abs(),
                    (df["low"] - prev_close).abs()], axis=1).max(axis=1, skipna=True)
    if len(df):
        tr.iloc[0] = df["high"].iloc[0] - df["low"].iloc[0]
    return tr.astype(float)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return _wilder(true_range(df), n)


def relative_volume(volume: pd.Series, n: int = 20) -> pd.Series:
    """Volume hari ini ÷ rata-rata n hari SEBELUMNYA (hari ini tidak ikut dirata-rata)."""
    return volume / volume.shift(1).rolling(n, min_periods=n).mean()


def prior_high(high: pd.Series, n: int) -> pd.Series:
    """High tertinggi n bar sebelumnya (tanpa bar hari ini) — level breakout."""
    return high.shift(1).rolling(n, min_periods=n).max()


def prior_low(low: pd.Series, n: int) -> pd.Series:
    return low.shift(1).rolling(n, min_periods=n).min()


def avg_value_traded(df: pd.DataFrame, n: int = 20) -> pd.Series:
    return (df["close"] * df["volume"]).rolling(n, min_periods=n).mean()


@dataclass
class Levels:
    supports: list[float]
    resistances: list[float]

    def nearest_support(self, price: float) -> float | None:
        below = [s for s in self.supports if s < price]
        return max(below) if below else None

    def nearest_resistance(self, price: float) -> float | None:
        above = [r for r in self.resistances if r > price]
        return min(above) if above else None


def swing_levels(df: pd.DataFrame, lookback: int = 120, window: int = 3) -> Levels:
    """Support/resistance dari swing (fractal): high/low yang menjadi ekstrem
    di jendela ±window bar. Hanya bar yang sudah 'terkonfirmasi' (punya window bar sesudahnya)."""
    d = df.iloc[-lookback:]
    highs, lows = d["high"].to_numpy(), d["low"].to_numpy()
    res, sup = [], []
    for i in range(window, len(d) - window):
        seg_h = highs[i - window:i + window + 1]
        seg_l = lows[i - window:i + window + 1]
        if highs[i] == seg_h.max():
            res.append(float(highs[i]))
        if lows[i] == seg_l.min():
            sup.append(float(lows[i]))
    return Levels(sorted(set(sup)), sorted(set(res)))
