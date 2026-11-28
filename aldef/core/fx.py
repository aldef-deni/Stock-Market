"""Konversi mata uang USD ↔ IDR. Kurs wajib berupa DataPoint yang fresh;
kalau kurs stale/missing, konversi DITOLAK (FxUnavailable), bukan memakai kurs tebakan.
"""

from __future__ import annotations

from aldef.core.models import DataPoint, Freshness, Source

SUPPORTED = {"USD", "IDR"}


class FxUnavailable(RuntimeError):
    pass


def convert(amount: float, from_ccy: str, to_ccy: str, usdidr: DataPoint | None) -> float:
    if from_ccy not in SUPPORTED or to_ccy not in SUPPORTED:
        raise ValueError(f"Mata uang tidak didukung: {from_ccy}->{to_ccy}")
    if from_ccy == to_ccy:
        return float(amount)
    if usdidr is None or not usdidr.usable or usdidr.value <= 0:
        status = usdidr.freshness.value if usdidr is not None else "missing"
        raise FxUnavailable(f"Kurs USDIDR tidak tersedia ({status})")
    if from_ccy == "USD":
        return float(amount) * usdidr.value
    return float(amount) / usdidr.value


def to_idr(amount: float, currency: str, usdidr: DataPoint | None) -> float:
    return convert(amount, currency, "IDR", usdidr)


def convert_point(dp: DataPoint, from_ccy: str, to_ccy: str, usdidr: DataPoint | None) -> DataPoint:
    """Konversi DataPoint; hasil mewarisi status terburuk antara nilai dan kurs."""
    if from_ccy == to_ccy:
        return dp
    if not dp.usable:
        return dp
    try:
        v = convert(dp.value, from_ccy, to_ccy, usdidr)
    except FxUnavailable as exc:
        return DataPoint(name=f"{dp.name}_{to_ccy.lower()}", value=None,
                         source=Source(provider=dp.source.provider, as_of=dp.source.as_of, note=str(exc)),
                         freshness=usdidr.freshness if usdidr is not None else Freshness.MISSING)
    note = f"kurs USDIDR {usdidr.value:.2f} ({usdidr.source.provider})"
    return DataPoint(name=f"{dp.name}_{to_ccy.lower()}", value=v,
                     source=Source(provider=dp.source.provider, as_of=dp.source.as_of, note=note))
