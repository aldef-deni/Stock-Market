"""Kalender bursa: hari libur, DST, sesi IDX dalam WIB, data stale per sesi."""

from datetime import date, datetime, timezone

import pytest

from aldef.core.calendars import CalendarOutOfRange, MarketCalendar
from aldef.core.timeutil import to_display

UTC = timezone.utc
nyse = MarketCalendar("NYSE", "XNYS")
idx = MarketCalendar("IDX", "XIDX")


def utc(*a):
    return datetime(*a, tzinfo=UTC)


# --- Hari libur ---------------------------------------------------------------
@pytest.mark.parametrize("d", [date(2026, 1, 1), date(2026, 7, 3), date(2026, 11, 26), date(2026, 12, 25)])
def test_nyse_holidays(d):
    assert not nyse.is_session(d)


def test_nyse_weekend_not_session():
    assert not nyse.is_session(date(2026, 11, 28))  # Sabtu


@pytest.mark.parametrize("d", [date(2026, 1, 1), date(2026, 8, 17), date(2026, 12, 25)])
def test_idx_holidays(d):
    assert not idx.is_session(d)


def test_nyse_half_day_after_thanksgiving():
    st = nyse.session_times(date(2026, 11, 27))
    assert st.close_utc == utc(2026, 11, 27, 18, 0)  # 13:00 ET


# --- DST -----------------------------------------------------------------------
def test_nyse_open_shifts_with_dst():
    # 2026: DST AS mulai 8 Maret, selesai 1 November.
    before = nyse.session_times(date(2026, 3, 6)).open_utc
    after = nyse.session_times(date(2026, 3, 9)).open_utc
    assert before == utc(2026, 3, 6, 14, 30)
    assert after == utc(2026, 3, 9, 13, 30)
    nov_before = nyse.session_times(date(2026, 10, 30)).open_utc
    nov_after = nyse.session_times(date(2026, 11, 2)).open_utc
    assert nov_before == utc(2026, 10, 30, 13, 30)
    assert nov_after == utc(2026, 11, 2, 14, 30)


def test_nyse_open_in_wib_changes_with_dst():
    summer = to_display(nyse.session_times(date(2026, 7, 1)).open_utc)
    winter = to_display(nyse.session_times(date(2026, 12, 1)).open_utc)
    assert (summer.hour, summer.minute) == (20, 30)
    assert (winter.hour, winter.minute) == (21, 30)


def test_idx_session_in_wib_no_dst():
    for d in (date(2026, 3, 5), date(2026, 11, 3)):
        st = idx.session_times(d)
        o, c = to_display(st.open_utc), to_display(st.close_utc)
        assert (o.hour, o.minute) == (9, 0)
        assert c.hour == 15


# --- Navigasi sesi -----------------------------------------------------------
def test_last_closed_session_skips_holiday():
    # Jumat 27 Nov 2026 22:00 UTC → sesi terakhir yang close adalah 27 Nov (half day)
    assert nyse.last_closed_session(utc(2026, 11, 27, 22, 0)) == date(2026, 11, 27)
    # Jumat 27 Nov 15:00 UTC (pasar masih buka) → sesi close terakhir = Rabu 25 Nov (26 libur)
    assert nyse.last_closed_session(utc(2026, 11, 27, 15, 0)) == date(2026, 11, 25)


def test_last_closed_session_idx_ahead_of_utc():
    # 4 Nov 2026 09:00 UTC = 16:00 WIB, IDX sudah close hari itu
    assert idx.last_closed_session(utc(2026, 11, 4, 9, 0)) == date(2026, 11, 4)
    # 4 Nov 2026 01:00 UTC = 08:00 WIB, belum open → sesi sebelumnya
    assert idx.last_closed_session(utc(2026, 11, 4, 1, 0)) == date(2026, 11, 3)


def test_next_session_over_weekend():
    st = nyse.next_session(utc(2026, 11, 28, 12, 0))  # Sabtu
    assert st.session == date(2026, 11, 30)


def test_next_session_returns_running_session():
    st = idx.next_session(utc(2026, 11, 3, 4, 0))  # 11:00 WIB, sesi berjalan
    assert st.session == date(2026, 11, 3)
    assert idx.is_open(utc(2026, 11, 3, 4, 0))


def test_sessions_behind_counts_only_trading_days():
    at = utc(2026, 11, 30, 22, 0)  # Senin malam UTC, NYSE sudah close
    assert nyse.sessions_behind(date(2026, 11, 30), at) == 0
    assert nyse.sessions_behind(date(2026, 11, 27), at) == 1  # weekend tidak dihitung
    assert nyse.sessions_behind(date(2026, 11, 24), at) == 3  # 25, 27, 30 (26 libur)


def test_job_times_relative_to_calendar():
    jt = nyse.job_times(date(2026, 3, 9), minutes_before_open=60, minutes_after_close=30)
    assert jt["premarket"] == utc(2026, 3, 9, 12, 30)
    assert jt["postclose"] == utc(2026, 3, 9, 20, 30)


def test_out_of_range_raises_not_guesses():
    with pytest.raises(CalendarOutOfRange):
        nyse.is_session(date(2035, 1, 2))


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        nyse.is_open(datetime(2026, 11, 3, 15, 0))
