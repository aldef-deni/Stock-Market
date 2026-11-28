"""Layanan data pasar: provider + cache Parquet + penilaian kesegaran + pencatatan sumber.

Aturan:
- Hanya bar sesi yang SUDAH close yang dipakai (bar intraday parsial dibuang).
- Data tidak diisi/ditebak. Kosong → `missing`; tertinggal dari sesi terakhir → `stale`.
- Setiap pengambilan dicatat ke tabel `data_fetches` + event log.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

import pandas as pd
from sqlalchemy.engine import Engine

from aldef.core import repo
from aldef.core.calendars import MarketCalendar
from aldef.core.events import EventLogger
from aldef.core.models import DataPoint, Freshness, Source
from aldef.core.storage import ParquetCache
from aldef.core.timeutil import utcnow
from aldef.providers.base import FxProvider, PriceProvider, ProviderError


@dataclass
class Bars:
    ticker: str
    market: str
    provider: str
    df: pd.DataFrame
    fetched_at: datetime
    as_of: datetime | None          # waktu close (UTC) bar terakhir
    freshness: Freshness
    sessions_behind: int | None
    note: str = ""
    from_cache: bool = False

    @property
    def source(self) -> Source:
        return Source(provider=self.provider, as_of=self.as_of, note=self.note or None)

    def last(self, column: str = "close", name: str | None = None) -> DataPoint:
        name = name or f"{self.ticker}.{column}"
        if self.df.empty or column not in self.df:
            return DataPoint.missing(name, self.provider, self.note or "tidak ada data")
        return DataPoint(name=name, value=float(self.df[column].iloc[-1]), source=self.source,
                         freshness=self.freshness)


class MarketData:
    def __init__(
        self,
        prices: PriceProvider,
        fx: FxProvider | None,
        cache: ParquetCache,
        *,
        history_days: int = 400,
        cache_ttl_minutes: int = 60,
        daily_max_sessions_behind: int = 0,
        fx_max_days: int = 3,
        engine: Engine | None = None,
        events: EventLogger | None = None,
        now_fn: Callable[[], datetime] = utcnow,
    ):
        self.prices = prices
        self.fx = fx
        self.cache = cache
        self.history_days = history_days
        self.ttl = timedelta(minutes=cache_ttl_minutes)
        self.max_behind = daily_max_sessions_behind
        self.fx_max_days = fx_max_days
        self.engine = engine
        self.events = events
        self.now = now_fn

    @classmethod
    def from_config(cls, cfg, *, engine=None, events=None, prices=None, fx=None, now_fn=utcnow):
        from aldef.providers import get_fx_provider, get_price_provider

        p = cfg.settings.providers
        prices = prices or get_price_provider(p.prices, request_pause_seconds=p.request_pause_seconds)
        if fx is None:
            fx = prices if p.fx == p.prices and isinstance(prices, FxProvider) else \
                get_fx_provider(p.fx, request_pause_seconds=p.request_pause_seconds)
        return cls(prices, fx, ParquetCache(cfg.data_dir / "ohlcv"),
                   history_days=p.history_days, cache_ttl_minutes=p.cache_ttl_minutes,
                   daily_max_sessions_behind=cfg.settings.freshness.daily_max_sessions_behind,
                   fx_max_days=cfg.settings.freshness.fx_max_days,
                   engine=engine, events=events, now_fn=now_fn)

    # ------------------------------------------------------------------------
    def _log(self, type_: str, level: str = "INFO", **kw):
        if self.events:
            self.events.log(type_, level, **kw)

    def daily(self, ticker: str, market: str, cal: MarketCalendar, *, run_id: str | None = None,
              use_cache: bool = True) -> Bars:
        now = self.now()
        provider = self.prices.name
        last_closed = cal.last_closed_session(now)
        note = ""
        from_cache = False
        df: pd.DataFrame | None = None
        fetched_at = now

        cached = self.cache.read(provider, ticker) if use_cache else None
        if cached is not None and cached.age(now) <= self.ttl:
            df, fetched_at, from_cache = cached.df, cached.fetched_at, True
        else:
            start = last_closed - timedelta(days=self.history_days)
            end = now.date() + timedelta(days=1)  # +1: bursa di depan UTC (IDX)
            try:
                df = self.prices.daily_bars(ticker, start, end)
                self.cache.write(provider, ticker, df, now)
            except ProviderError as exc:
                self._log("provider_error", "WARNING", run_id=run_id, ticker=ticker, error=str(exc))
                if cached is not None:
                    df, fetched_at, from_cache = cached.df, cached.fetched_at, True
                    note = f"provider gagal, memakai cache lama ({exc})"
                else:
                    note = f"provider gagal: {exc}"

        bars = self._assess(ticker, market, provider, df, fetched_at, cal, now, last_closed, note, from_cache)
        repo.record_fetch(self.engine, provider=provider, dataset="daily", ticker=ticker, as_of=bars.as_of,
                          fetched_at=bars.fetched_at, freshness=bars.freshness.value,
                          row_count=len(bars.df), note=bars.note or None, run_id=run_id)
        level = "INFO" if bars.freshness == Freshness.OK else "WARNING"
        self._log("data_daily", level, run_id=run_id, ticker=ticker, provider=provider,
                  freshness=bars.freshness.value, as_of=bars.as_of, rows=len(bars.df),
                  sessions_behind=bars.sessions_behind, from_cache=from_cache, note=bars.note)
        return bars

    def _assess(self, ticker, market, provider, df, fetched_at, cal, now, last_closed, note, from_cache) -> Bars:
        empty = pd.DataFrame(columns=["open", "high", "low", "close", "volume"],
                             index=pd.DatetimeIndex([], name="session"), dtype=float)
        if df is None or df.empty:
            return Bars(ticker, market, provider, empty, fetched_at, None, Freshness.MISSING, None,
                        note or "tidak ada data dari provider", from_cache)
        # Buang bar sesi yang belum close (parsial intraday) — tidak dipakai untuk sinyal harian.
        complete = df[df.index <= pd.Timestamp(last_closed)]
        if len(complete) < len(df):
            note = (note + "; " if note else "") + "bar sesi berjalan dibuang"
        if complete.empty:
            return Bars(ticker, market, provider, empty, fetched_at, None, Freshness.MISSING, None,
                        note or "tidak ada bar sesi yang sudah close", from_cache)
        last_bar = complete.index[-1].date()
        behind = cal.sessions_behind(last_bar, now)
        as_of = cal.session_times(last_bar).close_utc if cal.is_session(last_bar) else None
        freshness = Freshness.OK
        if behind > self.max_behind:
            freshness = Freshness.STALE
            note = (note + "; " if note else "") + f"tertinggal {behind} sesi (bar terakhir {last_bar})"
        return Bars(ticker, market, provider, complete, fetched_at, as_of, freshness, behind, note, from_cache)

    # ------------------------------------------------------------------------
    def usdidr(self, *, run_id: str | None = None) -> DataPoint:
        """Kurs USD/IDR harian terakhir. Stale jika lebih tua dari `fx_max_days` hari kalender."""
        return self.fx_history("USDIDR", days=15, run_id=run_id)[1]

    def fx_history(self, name: str = "USDIDR", *, days: int = 60,
                   run_id: str | None = None) -> tuple[pd.Series, DataPoint]:
        """Histori kurs harian + DataPoint kurs terakhir (dengan status kesegaran)."""
        empty = pd.Series(dtype=float, name=name)
        if self.fx is None:
            return empty, DataPoint.missing(name, "none", "FX provider tidak dikonfigurasi")
        now = self.now()
        provider = self.fx.name
        try:
            s = self.fx.daily_rates(name, now.date() - timedelta(days=days), now.date() + timedelta(days=1))
        except ProviderError as exc:
            self._log("provider_error", "WARNING", run_id=run_id, ticker=name, error=str(exc))
            stored = repo.latest_fx_rate(self.engine, name)
            if stored is not None:
                # Fallback: kurs terakhir yang tersimpan, as_of asli dipertahankan, status dari umurnya.
                age = (now.date() - stored["rate_date"]).days
                fresh = Freshness.OK if age <= self.fx_max_days else Freshness.STALE
                note = f"provider gagal; memakai kurs tersimpan {stored['rate_date']} ({stored['provider']})"
                repo.record_fetch(self.engine, provider=provider, dataset="fx", ticker=name,
                                  as_of=stored["as_of"], fetched_at=now, freshness=fresh.value, row_count=1,
                                  note=note, run_id=run_id)
                return empty, DataPoint(name=name, value=stored["rate"], freshness=fresh,
                                        source=Source(provider=f"{stored['provider']} (database)",
                                                      as_of=stored["as_of"], note=note))
            repo.record_fetch(self.engine, provider=provider, dataset="fx", ticker=name, as_of=None,
                              fetched_at=now, freshness="missing", row_count=0, note=str(exc), run_id=run_id)
            return empty, DataPoint.missing(name, provider, str(exc))
        s = s.dropna()
        if s.empty:
            repo.record_fetch(self.engine, provider=provider, dataset="fx", ticker=name, as_of=None,
                              fetched_at=now, freshness="missing", row_count=0, run_id=run_id)
            return empty, DataPoint.missing(name, provider, "kurs kosong")
        last_date = s.index[-1].date()
        rate = float(s.iloc[-1])
        as_of = datetime(last_date.year, last_date.month, last_date.day, tzinfo=timezone.utc)
        age_days = (now.date() - last_date).days
        freshness = Freshness.OK if age_days <= self.fx_max_days else Freshness.STALE
        note = f"bar harian {last_date}" + (f", umur {age_days} hari" if freshness != Freshness.OK else "")
        repo.save_fx_rate(self.engine, pair=name, rate_date=last_date, provider=provider, rate=rate, as_of=as_of)
        repo.record_fetch(self.engine, provider=provider, dataset="fx", ticker=name, as_of=as_of,
                          fetched_at=now, freshness=freshness.value, row_count=len(s), note=note, run_id=run_id)
        self._log("data_fx", "INFO" if freshness == Freshness.OK else "WARNING", run_id=run_id,
                  pair=name, rate=rate, as_of=as_of, freshness=freshness.value)
        return s, DataPoint(name=name, value=rate, source=Source(provider=provider, as_of=as_of, note=note),
                            freshness=freshness)
