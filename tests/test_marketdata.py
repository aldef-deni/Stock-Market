"""Layanan data: cache Parquet, penandaan stale/missing, bar parsial, pencatatan sumber."""

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
import sqlalchemy as sa

from aldef.core import schema
from aldef.core.calendars import MarketCalendar
from aldef.core.marketdata import MarketData
from aldef.core.models import Freshness
from aldef.core.storage import ParquetCache
from aldef.providers.base import ProviderError, normalize_ohlcv
from tests.fakes import FakeFxProvider, FakePriceProvider, make_bars

UTC = timezone.utc
NYSE = MarketCalendar("NYSE", "XNYS")
IDX = MarketCalendar("IDX", "XIDX")


def md(tmp_path, prices, fx=None, now=None, engine=None, **kw):
    now = now or datetime(2026, 11, 30, 22, 0, tzinfo=UTC)  # Senin, NYSE sudah close
    return MarketData(prices, fx, ParquetCache(tmp_path / "ohlcv"), engine=engine,
                      now_fn=lambda: now, **kw)


def test_fresh_data_ok(tmp_path, engine):
    df = make_bars("XNYS", date(2025, 10, 1), date(2026, 11, 30))
    m = md(tmp_path, FakePriceProvider({"AAPL": df}), engine=engine)
    bars = m.daily("AAPL", "NASDAQ", NYSE)
    assert bars.freshness == Freshness.OK
    assert bars.sessions_behind == 0
    assert bars.as_of == datetime(2026, 11, 30, 21, 0, tzinfo=UTC)  # close NYSE 16:00 ET (EST)
    dp = bars.last("close")
    assert dp.usable and dp.source.provider == "fake" and dp.source.as_of == bars.as_of
    rows = engine.connect().execute(sa.select(schema.data_fetches)).all()
    assert rows[0].freshness == "ok" and rows[0].ticker == "AAPL"


def test_stale_when_behind_last_closed_session(tmp_path):
    df = make_bars("XNYS", date(2025, 10, 1), date(2026, 11, 24))
    bars = md(tmp_path, FakePriceProvider({"AAPL": df})).daily("AAPL", "NASDAQ", NYSE)
    assert bars.freshness == Freshness.STALE
    assert bars.sessions_behind == 3
    assert not bars.last().usable  # nilai ada, tapi tidak boleh dipakai sebagai 'ok'
    assert bars.last().value is not None  # data tidak diubah/diisi


def test_missing_when_provider_returns_nothing(tmp_path):
    bars = md(tmp_path, FakePriceProvider({})).daily("ZZZZ", "NASDAQ", NYSE)
    assert bars.freshness == Freshness.MISSING
    assert bars.df.empty and bars.as_of is None
    assert bars.last().value is None


def test_missing_when_provider_fails_without_cache(tmp_path):
    bars = md(tmp_path, FakePriceProvider(fail={"AAPL"})).daily("AAPL", "NASDAQ", NYSE)
    assert bars.freshness == Freshness.MISSING
    assert "provider gagal" in bars.note


def test_partial_session_bar_dropped(tmp_path):
    # Selasa 1 Des 2026 15:00 UTC: sesi sedang berjalan, provider sudah kasih bar parsial.
    df = make_bars("XNYS", date(2025, 10, 1), date(2026, 12, 1))
    now = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    bars = md(tmp_path, FakePriceProvider({"AAPL": df}), now=now).daily("AAPL", "NASDAQ", NYSE)
    assert bars.df.index[-1].date() == date(2026, 11, 30)
    assert bars.freshness == Freshness.OK
    assert "dibuang" in bars.note


def test_cache_used_within_ttl(tmp_path):
    df = make_bars("XNYS", date(2025, 10, 1), date(2026, 11, 30))
    prov = FakePriceProvider({"AAPL": df})
    m = md(tmp_path, prov, cache_ttl_minutes=60)
    b1 = m.daily("AAPL", "NASDAQ", NYSE)
    b2 = m.daily("AAPL", "NASDAQ", NYSE)
    assert prov.calls == ["AAPL"]
    assert b2.from_cache and not b1.from_cache
    pd.testing.assert_frame_equal(b2.df, b1.df, check_freq=False)
    # histori dibatasi history_days (default 400 hari kalender)
    assert b1.df.index[0] >= pd.Timestamp(date(2026, 11, 30) - timedelta(days=400))


def test_expired_cache_used_as_fallback_and_marked(tmp_path):
    df = make_bars("XNYS", date(2025, 10, 1), date(2026, 11, 25))
    t0 = datetime(2026, 11, 25, 22, 0, tzinfo=UTC)
    md(tmp_path, FakePriceProvider({"AAPL": df}), now=t0).daily("AAPL", "NASDAQ", NYSE)
    # Lima hari kemudian provider gagal → pakai cache lama, tapi stale.
    later = md(tmp_path, FakePriceProvider(fail={"AAPL"}), now=datetime(2026, 11, 30, 22, 0, tzinfo=UTC))
    bars = later.daily("AAPL", "NASDAQ", NYSE)
    assert bars.from_cache
    assert bars.freshness == Freshness.STALE
    assert "cache lama" in bars.note


def test_idx_session_dates_and_freshness(tmp_path):
    df = make_bars("XIDX", date(2025, 10, 1), date(2026, 11, 27), start_price=4500)
    now = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)  # Sabtu 13:00 WIB
    bars = md(tmp_path, FakePriceProvider({"BBRI.JK": df}), now=now).daily("BBRI.JK", "IDX", IDX)
    assert bars.freshness == Freshness.OK
    assert bars.as_of == datetime(2026, 11, 27, 8, 50, tzinfo=UTC)


def test_normalize_ohlcv_no_fill():
    idx = pd.DatetimeIndex(["2026-11-02", "2026-11-03", "2026-11-03", "2026-11-04"]).tz_localize("America/New_York")
    raw = pd.DataFrame({"Open": [1, 2, 2.5, None], "High": [1, 2, 2.5, 3], "Low": [1, 2, 2.5, 3],
                        "Close": [1, 2, 2.6, 3], "Volume": [10, 20, 25, 30]}, index=idx)
    out = normalize_ohlcv(raw)
    assert list(out.index.strftime("%Y-%m-%d")) == ["2026-11-02", "2026-11-03"]  # duplikat→last, NaN dibuang
    assert out.loc["2026-11-03", "close"] == 2.6
    assert out.index.tz is None


def test_normalize_rejects_missing_columns():
    with pytest.raises(ProviderError):
        normalize_ohlcv(pd.DataFrame({"close": [1.0]}, index=pd.DatetimeIndex(["2026-11-02"])))


# --- FX ------------------------------------------------------------------------
def _fx_series(last: date, rate: float = 16_250.0) -> pd.Series:
    days = pd.bdate_range(last - timedelta(days=20), last)
    return pd.Series([rate] * len(days), index=days, dtype=float)


def test_usdidr_ok_and_saved(tmp_path, engine):
    m = md(tmp_path, FakePriceProvider(), fx=FakeFxProvider(_fx_series(date(2026, 11, 30))), engine=engine)
    dp = m.usdidr()
    assert dp.usable and dp.value == 16_250.0
    assert dp.source.provider == "fakefx"
    row = engine.connect().execute(sa.select(schema.fx_rates)).one()
    assert row.rate == 16_250.0 and row.rate_date == date(2026, 11, 30)


def test_usdidr_stale(tmp_path):
    m = md(tmp_path, FakePriceProvider(), fx=FakeFxProvider(_fx_series(date(2026, 11, 20))), fx_max_days=3)
    dp = m.usdidr()
    assert dp.freshness == Freshness.STALE and not dp.usable


def test_usdidr_missing_on_failure(tmp_path):
    dp = md(tmp_path, FakePriceProvider(), fx=FakeFxProvider(fail=True)).usdidr()
    assert dp.freshness == Freshness.MISSING and dp.value is None


def test_fx_upsert_same_day(tmp_path, engine):
    m = md(tmp_path, FakePriceProvider(), fx=FakeFxProvider(_fx_series(date(2026, 11, 30), 16_000)), engine=engine)
    m.usdidr()
    m.fx = FakeFxProvider(_fx_series(date(2026, 11, 30), 16_100))
    m.usdidr()
    rows = engine.connect().execute(sa.select(schema.fx_rates)).all()
    assert len(rows) == 1 and rows[0].rate == 16_100


def test_usdidr_falls_back_to_stored_rate(tmp_path, engine):
    m = md(tmp_path, FakePriceProvider(), fx=FakeFxProvider(_fx_series(date(2026, 11, 30), 16_200)), engine=engine)
    m.usdidr()
    m.fx = FakeFxProvider(fail=True)
    dp = m.usdidr()
    assert dp.usable and dp.value == 16_200
    assert "database" in dp.source.provider and "kurs tersimpan" in dp.source.note
    assert dp.source.as_of == datetime(2026, 11, 30, tzinfo=UTC)


def test_usdidr_stored_rate_too_old_is_stale(tmp_path, engine):
    m = md(tmp_path, FakePriceProvider(), fx=FakeFxProvider(_fx_series(date(2026, 11, 20))), engine=engine,
           fx_max_days=3)
    m.usdidr()
    m.fx = FakeFxProvider(fail=True)
    assert m.usdidr().freshness == Freshness.STALE
