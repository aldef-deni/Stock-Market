"""Cache OHLCV dalam Parquet: data/ohlcv/<provider>/<ticker>.parquet + sidecar .json (waktu fetch)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from aldef.core.timeutil import iso_utc, parse_iso_utc


def _safe(ticker: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", lambda m: f"_{ord(m.group()):02x}_", ticker)


@dataclass
class CachedFrame:
    df: pd.DataFrame
    fetched_at: datetime
    provider: str

    def age(self, now: datetime) -> timedelta:
        return now - self.fetched_at


class ParquetCache:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _paths(self, provider: str, ticker: str) -> tuple[Path, Path]:
        base = self.root / provider / _safe(ticker)
        return base.with_suffix(".parquet"), base.with_suffix(".json")

    def read(self, provider: str, ticker: str) -> CachedFrame | None:
        pq, meta = self._paths(provider, ticker)
        if not (pq.exists() and meta.exists()):
            return None
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            df = pd.read_parquet(pq)
        except Exception:
            return None  # cache rusak → dianggap tidak ada (akan diambil ulang)
        df.index = pd.DatetimeIndex(df.index, name="session").as_unit("ns")
        return CachedFrame(df=df, fetched_at=parse_iso_utc(info["fetched_at"]), provider=provider)

    def write(self, provider: str, ticker: str, df: pd.DataFrame, fetched_at: datetime) -> None:
        pq, meta = self._paths(provider, ticker)
        pq.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(pq)
        meta.write_text(json.dumps({"ticker": ticker, "provider": provider,
                                    "fetched_at": iso_utc(fetched_at), "rows": len(df)}), encoding="utf-8")
