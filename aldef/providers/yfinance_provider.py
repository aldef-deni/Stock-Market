"""Implementasi provider berbasis yfinance.

PERINGATAN: yfinance memakai endpoint Yahoo Finance yang TIDAK resmi. Data bisa telat,
tidak lengkap, berubah format, atau terkena rate limit. Jangan dipakai sebagai
satu-satunya dasar keputusan. Patuhi ToS Yahoo.
"""

from __future__ import annotations

import time
from datetime import date, timedelta

import pandas as pd

from aldef.core.timeutil import utcnow
from aldef.providers.base import (
    CorporateEvent, FxProvider, InstrumentProfile, PriceProvider, ProviderError, normalize_ohlcv,
)

FX_SYMBOLS = {"USDIDR": "IDR=X"}


class _Throttle:
    def __init__(self, pause: float):
        self.pause = pause
        self._last = 0.0

    def wait(self) -> None:
        delta = time.monotonic() - self._last
        if delta < self.pause:
            time.sleep(self.pause - delta)
        self._last = time.monotonic()


class YFinanceProvider(PriceProvider, FxProvider):
    name = "yfinance"

    def __init__(self, request_pause_seconds: float = 1.0):
        import yfinance  # import lambat; tunda sampai dipakai

        self._yf = yfinance
        self._throttle = _Throttle(request_pause_seconds)

    def _history(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        self._throttle.wait()
        try:
            df = self._yf.Ticker(symbol).history(
                start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
                interval="1d", auto_adjust=False, actions=False, raise_errors=True,
            )
        except Exception as exc:
            raise ProviderError(f"yfinance gagal untuk {symbol}: {exc}") from exc
        return df

    # --- PriceProvider -----------------------------------------------------
    def daily_bars(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        return normalize_ohlcv(self._history(ticker, start, end))

    def profile(self, ticker: str) -> InstrumentProfile:
        self._throttle.wait()
        try:
            info = self._yf.Ticker(ticker).info or {}
        except Exception as exc:
            raise ProviderError(f"yfinance info gagal untuk {ticker}: {exc}") from exc
        return InstrumentProfile(
            ticker=ticker, name=info.get("longName") or info.get("shortName"),
            sector=info.get("sector"), industry=info.get("industry"),
            exchange=info.get("exchange"), currency=info.get("currency"),
            provider=self.name, fetched_at=utcnow(),
        )

    FUNDAMENTAL_FIELDS = {
        "pe": "trailingPE", "forward_pe": "forwardPE", "pb": "priceToBook",
        "ps": "priceToSalesTrailing12Months", "market_cap": "marketCap", "roe": "returnOnEquity",
        "debt_to_equity": "debtToEquity", "profit_margin": "profitMargins", "dividend_yield": "dividendYield",
        "sector": "sector", "industry": "industry", "currency": "currency",
    }

    def fundamentals(self, ticker: str) -> dict:
        """Ringkasan fundamental dari Ticker.info. Field yang tidak ada → None (tidak ditebak)."""
        self._throttle.wait()
        try:
            info = self._yf.Ticker(ticker).info or {}
        except Exception as exc:
            raise ProviderError(f"yfinance info gagal untuk {ticker}: {exc.__class__.__name__}") from None
        out = {}
        for k, src in self.FUNDAMENTAL_FIELDS.items():
            v = info.get(src)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                v = None if v != v else float(v)  # NaN → None
            out[k] = v
        out["provider"] = self.name
        return out

    def option_expiries(self, ticker: str) -> list[date]:
        self._throttle.wait()
        try:
            exps = self._yf.Ticker(ticker).options or ()
        except Exception as exc:
            raise ProviderError(f"yfinance options gagal untuk {ticker}: {exc.__class__.__name__}") from None
        return sorted(date.fromisoformat(e) for e in exps)

    def option_chain(self, ticker: str, expiry: date) -> tuple[pd.DataFrame, pd.DataFrame]:
        self._throttle.wait()
        try:
            ch = self._yf.Ticker(ticker).option_chain(expiry.isoformat())
        except Exception as exc:
            raise ProviderError(f"yfinance option_chain gagal untuk {ticker}: {exc.__class__.__name__}") from None
        return ch.calls, ch.puts

    def corporate_events(self, ticker: str) -> list[CorporateEvent]:
        """Jadwal earnings & dividen dari `Ticker.calendar`. Kosong jika tidak tersedia."""
        self._throttle.wait()
        now = utcnow()
        try:
            cal = self._yf.Ticker(ticker).calendar or {}
        except Exception as exc:
            raise ProviderError(f"yfinance calendar gagal untuk {ticker}: {exc}") from exc
        events: list[CorporateEvent] = []
        for d in cal.get("Earnings Date", []) or []:
            events.append(CorporateEvent(ticker, "earnings", pd.Timestamp(d).date(), self.name, now))
        for key, kind in (("Ex-Dividend Date", "ex_dividend"), ("Dividend Date", "dividend_payment")):
            if cal.get(key):
                events.append(CorporateEvent(ticker, kind, pd.Timestamp(cal[key]).date(), self.name, now))
        return events

    # --- FxProvider --------------------------------------------------------
    def daily_rates(self, pair: str, start: date, end: date) -> pd.Series:
        symbol = FX_SYMBOLS.get(pair)
        if symbol is None:
            raise ProviderError(f"Pair FX tidak didukung: {pair}")
        df = self._history(symbol, start, end)
        if df.empty:
            return pd.Series(dtype=float, name=pair)
        s = df["Close"].astype(float).dropna()
        idx = pd.DatetimeIndex(s.index)
        s.index = (idx.tz_localize(None) if idx.tz is not None else idx).normalize()
        s = s[~s.index.duplicated(keep="last")].sort_index()
        s.name = pair
        return s
