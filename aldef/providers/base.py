"""Interface data provider. Implementasi bisa diganti (yfinance → vendor berbayar)
tanpa mengubah modul analisa.

Kontrak OHLCV harian:
- index: `pd.DatetimeIndex` bernama "session", tanggal sesi (naive, tanpa jam),
- kolom: open, high, low, close, volume (float), terurut naik, tanpa duplikat,
- TIDAK ada pengisian otomatis (no ffill/interpolasi): baris kosong dibuang.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

OHLCV_COLUMNS = ["open", "high", "low", "close", "volume"]


class ProviderError(RuntimeError):
    """Kegagalan mengambil data (jaringan, rate limit, ticker tidak ada)."""


@dataclass
class InstrumentProfile:
    ticker: str
    name: str | None = None
    sector: str | None = None
    industry: str | None = None
    exchange: str | None = None
    currency: str | None = None
    provider: str = ""
    fetched_at: datetime | None = None


@dataclass
class CorporateEvent:
    """Event terjadwal, mis. earnings atau ex-dividend."""

    ticker: str
    kind: str                 # "earnings" | "ex_dividend" | "dividend_payment" | "split"
    date: date
    provider: str
    fetched_at: datetime
    value: float | None = None
    url: str | None = None


@dataclass
class NewsItem:
    title: str
    url: str
    source: str
    kind: str                         # "rss" | "filing"
    published_at: datetime | None
    fetched_at: datetime
    ticker: str | None = None
    market: str | None = None
    summary: str = ""
    form_type: str | None = None      # mis. "8-K"
    tags: list[str] = field(default_factory=list)


@dataclass
class IpoRecord:
    ticker: str
    market: str
    company: str | None
    listing_date: date | None
    offer_price: float | None
    status: str               # "upcoming" | "priced" | "listed"
    source: str
    url: str | None = None


class PriceProvider(ABC):
    name: str

    @abstractmethod
    def daily_bars(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        """OHLCV harian [start, end] sesuai kontrak di atas. Lempar ProviderError jika gagal."""

    def profile(self, ticker: str) -> InstrumentProfile:  # pragma: no cover - opsional
        raise NotImplementedError

    def corporate_events(self, ticker: str) -> list[CorporateEvent]:  # pragma: no cover - opsional
        return []

    def fundamentals(self, ticker: str) -> dict:  # pragma: no cover - opsional
        raise NotImplementedError(f"{self.name}: data fundamental tidak didukung")

    def option_expiries(self, ticker: str) -> list[date]:  # pragma: no cover - opsional
        raise NotImplementedError(f"{self.name}: data opsi tidak didukung")

    def option_chain(self, ticker: str, expiry: date) -> tuple[pd.DataFrame, pd.DataFrame]:  # pragma: no cover
        """(calls, puts) mentah; dinormalisasi oleh modules.options.normalize_chain."""
        raise NotImplementedError(f"{self.name}: data opsi tidak didukung")


class FxProvider(ABC):
    name: str

    @abstractmethod
    def daily_rates(self, pair: str, start: date, end: date) -> pd.Series:
        """Kurs harian (close) untuk pair mis. 'USDIDR'. Index tanggal naik."""


class SymbolProvider(ABC):
    name: str

    @abstractmethod
    def symbols(self, market: str) -> pd.DataFrame:
        """Kolom minimal: ticker, name, exchange, is_etf."""


class NewsProvider(ABC):
    name: str

    @abstractmethod
    def fetch(self, ticker: str, market: str) -> list[NewsItem]:
        ...


class IpoProvider(ABC):
    name: str

    @abstractmethod
    def calendar(self, market: str) -> list[IpoRecord]:
        ...


def normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Paksa frame mengikuti kontrak OHLCV. Tidak mengisi nilai kosong."""
    if df is None or df.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNS, index=pd.DatetimeIndex([], name="session"), dtype=float)
    out = df.rename(columns=str.lower)
    missing = [c for c in OHLCV_COLUMNS if c not in out.columns]
    if missing:
        raise ProviderError(f"Kolom OHLCV hilang: {missing}")
    out = out[OHLCV_COLUMNS].astype(float)
    idx = pd.DatetimeIndex(out.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)  # tanggal lokal bursa; jam dibuang
    out.index = idx.normalize().as_unit("ns")
    out.index.name = "session"
    out = out[~out.index.duplicated(keep="last")].sort_index()
    out = out.dropna(subset=["open", "high", "low", "close"])
    return out
