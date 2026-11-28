"""Utilitas waktu. Aturan: semua waktu internal & tersimpan = UTC (timezone-aware).

Waktu naive (tanpa tzinfo) DITOLAK supaya tidak ada asumsi zona waktu diam-diam.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd

UTC = timezone.utc
DEFAULT_DISPLAY_TZ = "Asia/Jakarta"


class NaiveDatetimeError(ValueError):
    """Dilempar jika menerima datetime tanpa zona waktu."""


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(dt: datetime | pd.Timestamp) -> datetime:
    """Konversi datetime aware ke UTC. Datetime naive ditolak."""
    if isinstance(dt, pd.Timestamp):
        if dt.tzinfo is None:
            raise NaiveDatetimeError(f"Timestamp tanpa zona waktu: {dt!r}")
        return dt.tz_convert("UTC").to_pydatetime()
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise NaiveDatetimeError(f"Datetime tanpa zona waktu: {dt!r}")
    return dt.astimezone(UTC)


def to_display(dt: datetime, tz: str = DEFAULT_DISPLAY_TZ) -> datetime:
    return ensure_utc(dt).astimezone(ZoneInfo(tz))


def iso_utc(dt: datetime | None) -> str | None:
    """Format ISO8601 UTC dengan akhiran 'Z', mis. 2026-11-28T02:00:00Z."""
    if dt is None:
        return None
    dt = ensure_utc(dt)
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(s: str) -> datetime:
    """Parse string ISO8601 yang WAJIB punya offset/Z."""
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return ensure_utc(dt)


def fmt_display(dt: datetime | None, tz: str = DEFAULT_DISPLAY_TZ) -> str:
    """Format untuk manusia, mis. '28-11-2026 09:00 WIB'."""
    if dt is None:
        return "-"
    local = to_display(dt, tz)
    label = "WIB" if tz == "Asia/Jakarta" else local.tzname()
    return f"{local:%d-%m-%Y %H:%M} {label}"


def utc_date(dt: datetime) -> date:
    return ensure_utc(dt).date()
