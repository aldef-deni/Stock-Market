"""Konversi kurs USD ↔ IDR."""

from datetime import datetime, timezone

import pytest

from aldef.core.fx import FxUnavailable, convert, convert_point, to_idr
from aldef.core.models import DataPoint, Freshness, Source

UTC = timezone.utc
AS_OF = datetime(2026, 11, 27, tzinfo=UTC)


def rate(v=16_000.0, fresh=Freshness.OK):
    return DataPoint(name="USDIDR", value=v, source=Source(provider="fakefx", as_of=AS_OF), freshness=fresh)


def test_usd_to_idr():
    assert convert(100, "USD", "IDR", rate()) == 1_600_000


def test_idr_to_usd():
    assert convert(1_600_000, "IDR", "USD", rate()) == pytest.approx(100)


def test_same_currency_needs_no_rate():
    assert to_idr(5_000, "IDR", None) == 5_000
    assert convert(10, "USD", "USD", None) == 10


def test_roundtrip():
    r = rate(15_873.5)
    assert convert(convert(123.45, "USD", "IDR", r), "IDR", "USD", r) == pytest.approx(123.45)


@pytest.mark.parametrize("bad", [None, rate(fresh=Freshness.STALE), rate(fresh=Freshness.MISSING),
                                 DataPoint.missing("USDIDR", "x"), rate(v=0.0)])
def test_unusable_rate_refused(bad):
    with pytest.raises(FxUnavailable):
        convert(100, "USD", "IDR", bad)


def test_unsupported_currency():
    with pytest.raises(ValueError):
        convert(1, "EUR", "IDR", rate())


def test_convert_point_carries_source_and_note():
    price = DataPoint(name="max_loss", value=50.0, source=Source(provider="calc", as_of=AS_OF))
    out = convert_point(price, "USD", "IDR", rate())
    assert out.value == 800_000 and out.usable
    assert "USDIDR 16000.00" in out.source.note


def test_convert_point_stale_rate_yields_unusable():
    price = DataPoint(name="max_loss", value=50.0, source=Source(provider="calc", as_of=AS_OF))
    out = convert_point(price, "USD", "IDR", rate(fresh=Freshness.STALE))
    assert out.value is None and out.freshness == Freshness.STALE
