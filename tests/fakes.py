"""Provider palsu & pembuat data sintetis untuk test (tanpa jaringan)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from aldef.core.calendars import MarketCalendar
from aldef.providers.base import FxProvider, PriceProvider, ProviderError, normalize_ohlcv


def make_bars(calendar_code: str, start: date, end: date, *, start_price: float = 100.0,
              drift: float = 0.0, vol: float = 0.0, volume: float = 1_000_000, seed: int = 1) -> pd.DataFrame:
    """OHLCV sintetis hanya pada hari bursa sesuai kalender."""
    cal = MarketCalendar("X", calendar_code)
    sessions = pd.DatetimeIndex(cal.sessions_between(start, end))
    rng = np.random.default_rng(seed)
    rets = drift + vol * rng.standard_normal(len(sessions))
    close = start_price * np.cumprod(1 + rets)
    open_ = np.concatenate([[start_price], close[:-1]])
    high = np.maximum(open_, close) * 1.01
    low = np.minimum(open_, close) * 0.99
    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                       "volume": np.full(len(sessions), float(volume))}, index=sessions)
    return normalize_ohlcv(df)


class FakePriceProvider(PriceProvider):
    name = "fake"

    def __init__(self, frames: dict[str, pd.DataFrame] | None = None, fail: set[str] | None = None):
        self.frames = frames or {}
        self.fail = fail or set()
        self.calls: list[str] = []

    def daily_bars(self, ticker, start, end):
        self.calls.append(ticker)
        if ticker in self.fail:
            raise ProviderError(f"simulasi gagal {ticker}")
        df = self.frames.get(ticker)
        if df is None:
            return normalize_ohlcv(None)
        return df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]


class FakeFxProvider(FxProvider):
    name = "fakefx"

    def __init__(self, series: pd.Series | None = None, fail: bool = False):
        self.series = series
        self.fail = fail

    def daily_rates(self, pair, start, end):
        if self.fail:
            raise ProviderError("simulasi fx gagal")
        if self.series is None:
            return pd.Series(dtype=float)
        s = self.series
        return s[(s.index >= pd.Timestamp(start)) & (s.index <= pd.Timestamp(end))]
