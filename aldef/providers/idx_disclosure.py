"""Keterbukaan informasi IDX dari file CSV manual (sumber resmi: idx.co.id, diisi manual/ekspor).

Format CSV (UTF-8, header wajib): date,ticker,title,url
- date: YYYY-MM-DD (dianggap 00:00 WIB) atau ISO8601 dengan offset
- ticker: dengan akhiran .JK
Situs idx.co.id tidak di-scrape otomatis (anti-bot & ToS).
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aldef.core.timeutil import ensure_utc, utcnow
from aldef.providers.base import NewsItem, NewsProvider, ProviderError

WIB = timezone(timedelta(hours=7))


def _parse_date(s: str) -> datetime:
    s = s.strip()
    if len(s) == 10:
        return datetime.fromisoformat(s).replace(tzinfo=WIB).astimezone(timezone.utc)
    return ensure_utc(datetime.fromisoformat(s.replace("Z", "+00:00")))


class IdxManualDisclosureProvider(NewsProvider):
    name = "idx_disclosure_manual"

    def __init__(self, path: Path):
        self.path = Path(path)

    def fetch(self, ticker: str, market: str) -> list[NewsItem]:
        if not self.path.exists():
            raise ProviderError(f"File keterbukaan informasi tidak ada: {self.path}")
        now = utcnow()
        out = []
        with self.path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            missing = {"date", "ticker", "title", "url"} - set(reader.fieldnames or [])
            if missing:
                raise ProviderError(f"{self.path}: kolom hilang {sorted(missing)}")
            for row in reader:
                if row["ticker"].strip().upper() != ticker.upper():
                    continue
                out.append(NewsItem(title=row["title"].strip(), url=row["url"].strip(), source=self.name,
                                    kind="filing", published_at=_parse_date(row["date"]), fetched_at=now,
                                    ticker=ticker, market=market))
        return out
