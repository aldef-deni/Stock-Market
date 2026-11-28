"""Kalender IPO.

- AS: endpoint publik kalender IPO Nasdaq (api.nasdaq.com) — TIDAK resmi sebagai API,
  format bisa berubah. Gagal → ditandai missing.
- IDX: file CSV manual data/ipo_idx.csv (kolom: ticker,company,listing_date,offer_price,status,url),
  diisi dari e-IPO / pengumuman BEI.
"""

from __future__ import annotations

import csv
from datetime import date, datetime
from pathlib import Path

from aldef.providers.base import IpoProvider, IpoRecord, ProviderError
from aldef.providers.http import HttpClient

NASDAQ_IPO_URL = "https://api.nasdaq.com/api/ipo/calendar?date={ym}"
PAGE_URL = "https://www.nasdaq.com/market-activity/ipos"


def _us_date(s: str | None) -> date | None:
    if not s:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _price(s) -> float | None:
    if s in (None, "", "-"):
        return None
    try:
        return float(str(s).replace("$", "").replace(",", "").split("-")[0])
    except ValueError:
        return None


def _exchange_to_market(ex: str | None) -> str | None:
    ex = (ex or "").upper()
    if "NASDAQ" in ex:
        return "NASDAQ"
    if ex.startswith("NYSE") and "AMERICAN" not in ex and "ARCA" not in ex:
        return "NYSE"
    return None


def parse_nasdaq_calendar(payload: dict) -> list[IpoRecord]:
    data = (payload or {}).get("data") or {}
    out: list[IpoRecord] = []
    priced = ((data.get("priced") or {}).get("rows")) or []
    for r in priced:
        m = _exchange_to_market(r.get("proposedExchange"))
        t = (r.get("proposedTickerSymbol") or "").strip()
        if not m or not t:
            continue
        out.append(IpoRecord(ticker=t, market=m, company=r.get("companyName"),
                             listing_date=_us_date(r.get("pricedDate")),
                             offer_price=_price(r.get("proposedSharePrice")), status="priced",
                             source="nasdaq_ipo_calendar", url=PAGE_URL))
    upcoming = (((data.get("upcoming") or {}).get("upcomingTable") or {}).get("rows")) or []
    for r in upcoming:
        m = _exchange_to_market(r.get("proposedExchange"))
        t = (r.get("proposedTickerSymbol") or "").strip()
        if not m or not t:
            continue
        out.append(IpoRecord(ticker=t, market=m, company=r.get("companyName"),
                             listing_date=_us_date(r.get("expectedPriceDate")),
                             offer_price=_price(r.get("proposedSharePrice")), status="upcoming",
                             source="nasdaq_ipo_calendar", url=PAGE_URL))
    return out


class NasdaqIpoCalendar(IpoProvider):
    name = "nasdaq_ipo_calendar"

    def __init__(self, http: HttpClient | None = None):
        self.http = http or HttpClient(pause_seconds=1.0)

    def calendar(self, market: str, months: list[str] | None = None) -> list[IpoRecord]:
        months = months or [date.today().strftime("%Y-%m")]
        out: list[IpoRecord] = []
        for ym in months:
            resp = self.http.get(NASDAQ_IPO_URL.format(ym=ym), headers={"Accept": "application/json"})
            try:
                out.extend(parse_nasdaq_calendar(resp.json()))
            except ValueError as exc:
                raise ProviderError(f"Respons kalender IPO Nasdaq tidak valid: {exc}") from exc
        return [r for r in out if r.market == market]


class IdxIpoCsv(IpoProvider):
    name = "idx_ipo_manual"

    def __init__(self, path: Path):
        self.path = Path(path)

    def calendar(self, market: str = "IDX", months=None) -> list[IpoRecord]:
        if not self.path.exists():
            raise ProviderError(f"File IPO IDX tidak ada: {self.path}")
        out = []
        with self.path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                t = row["ticker"].strip().upper()
                if not t.endswith(".JK"):
                    raise ProviderError(f"Ticker IPO IDX wajib berakhiran .JK: {t}")
                out.append(IpoRecord(ticker=t, market="IDX", company=row.get("company") or None,
                                     listing_date=date.fromisoformat(row["listing_date"]) if row.get("listing_date") else None,
                                     offer_price=_price(row.get("offer_price")),
                                     status=(row.get("status") or "listed").strip(), source=self.name,
                                     url=row.get("url") or None))
        return out
