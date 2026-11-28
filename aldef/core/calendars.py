"""Kalender bursa berbasis `exchange_calendars` (XNYS untuk NYSE/NASDAQ, XIDX untuk IDX).

Jam bursa, hari libur, dan pergantian DST TIDAK di-hard-code — semuanya dari library.
Catatan: library hanya mencakup ±1 tahun ke depan; di luar itu dilempar
`CalendarOutOfRange` (bukan ditebak).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache

import exchange_calendars as xcals
import pandas as pd

from aldef.core.timeutil import ensure_utc


class CalendarOutOfRange(ValueError):
    pass


@lru_cache(maxsize=8)
def _get(code: str) -> xcals.ExchangeCalendar:
    return xcals.get_calendar(code)


@dataclass(frozen=True)
class SessionTimes:
    session: date
    open_utc: datetime
    close_utc: datetime


class MarketCalendar:
    def __init__(self, market: str, calendar_code: str):
        self.market = market
        self.code = calendar_code
        self.cal = _get(calendar_code)

    # --- helpers -------------------------------------------------------------
    def _check_range(self, d: date) -> pd.Timestamp:
        ts = pd.Timestamp(d)
        if ts < self.cal.first_session or ts > self.cal.last_session:
            raise CalendarOutOfRange(
                f"{self.code}: {d} di luar jangkauan kalender "
                f"({self.cal.first_session.date()} s/d {self.cal.last_session.date()})"
            )
        return ts

    # --- query ---------------------------------------------------------------
    def is_session(self, d: date) -> bool:
        return bool(self.cal.is_session(self._check_range(d)))

    def session_times(self, d: date) -> SessionTimes:
        ts = self._check_range(d)
        if not self.cal.is_session(ts):
            raise ValueError(f"{self.code}: {d} bukan hari bursa")
        return SessionTimes(
            session=d,
            open_utc=self.cal.session_open(ts).to_pydatetime(),
            close_utc=self.cal.session_close(ts).to_pydatetime(),
        )

    def is_open(self, at: datetime) -> bool:
        at = ensure_utc(at)
        return bool(self.cal.is_open_on_minute(pd.Timestamp(at), ignore_breaks=False))

    def last_closed_session(self, at: datetime) -> date:
        """Sesi terakhir yang SUDAH close pada waktu `at` (UTC)."""
        at = ensure_utc(at)
        d = at.date() + timedelta(days=1)  # mulai dari besok (aman utk zona waktu di depan UTC)
        for _ in range(30):
            if self.is_session(d) and self.session_times(d).close_utc <= at:
                return d
            d -= timedelta(days=1)
        raise CalendarOutOfRange(f"{self.code}: tidak menemukan sesi close sebelum {at}")

    def next_session(self, at: datetime) -> SessionTimes:
        """Sesi berikutnya yang BELUM open pada waktu `at`, atau sesi yang sedang berjalan."""
        at = ensure_utc(at)
        d = at.date() - timedelta(days=1)
        for _ in range(30):
            if self.is_session(d):
                st = self.session_times(d)
                if st.close_utc > at:
                    return st
            d += timedelta(days=1)
        raise CalendarOutOfRange(f"{self.code}: tidak menemukan sesi setelah {at}")

    def sessions_between(self, start: date, end: date) -> list[date]:
        self._check_range(start)
        self._check_range(end)
        return [s.date() for s in self.cal.sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))]

    def sessions_behind(self, last_bar: date, at: datetime) -> int:
        """Berapa sesi yang sudah close setelah `last_bar` (0 = data up-to-date)."""
        last_closed = self.last_closed_session(at)
        if last_bar >= last_closed:
            return 0
        sessions = self.sessions_between(last_bar, last_closed)
        return len([s for s in sessions if s > last_bar])

    def job_times(
        self, d: date, minutes_before_open: int, minutes_after_close: int
    ) -> dict[str, datetime]:
        st = self.session_times(d)
        return {
            "premarket": st.open_utc - timedelta(minutes=minutes_before_open),
            "postclose": st.close_utc + timedelta(minutes=minutes_after_close),
        }


def for_market(market: str, settings) -> MarketCalendar:
    """Ambil kalender pasar dari settings (AppConfig.settings)."""
    m = settings.markets[market]
    return MarketCalendar(market, m.calendar)
