"""SEC EDGAR — filing resmi (8-K dll).

Kepatuhan (https://www.sec.gov/os/accessing-edgar-data):
- WAJIB header User-Agent berisi nama + email kontak → dari env EDGAR_USER_AGENT.
- Maksimal 10 request/detik → throttle.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from aldef.core.timeutil import utcnow
from aldef.providers.base import NewsItem, NewsProvider, ProviderError
from aldef.providers.http import HttpClient

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"


class EdgarProvider(NewsProvider):
    name = "sec_edgar"

    def __init__(self, user_agent: str, forms: list[str], lookback_days: int = 7,
                 item_tags: dict[str, list[str]] | None = None, pause_seconds: float = 0.2,
                 http: HttpClient | None = None):
        if not user_agent or "@" not in user_agent:
            raise ValueError("EDGAR_USER_AGENT wajib berisi nama dan email kontak")
        self.forms = set(forms)
        self.lookback_days = lookback_days
        self.item_tags = item_tags or {}
        self.http = http or HttpClient(user_agent=user_agent, pause_seconds=pause_seconds)
        self._cik: dict[str, int] | None = None

    def cik_for(self, ticker: str) -> int | None:
        if self._cik is None:
            data = self.http.get(TICKERS_URL).json()
            self._cik = {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}
        t = ticker.upper()
        return self._cik.get(t) or self._cik.get(t.replace(".", "-")) or self._cik.get(t.replace("-", "."))

    def fetch(self, ticker: str, market: str) -> list[NewsItem]:
        cik = self.cik_for(ticker)
        if cik is None:
            raise ProviderError(f"CIK tidak ditemukan untuk {ticker}")
        data = self.http.get(SUBMISSIONS_URL.format(cik=cik)).json()
        recent = data.get("filings", {}).get("recent", {})
        return self.parse_recent(ticker, market, cik, recent, today=utcnow().date())

    def parse_recent(self, ticker: str, market: str, cik: int, recent: dict, *, today: date) -> list[NewsItem]:
        cutoff = today - timedelta(days=self.lookback_days)
        now = utcnow()
        forms = recent.get("form", [])
        out: list[NewsItem] = []
        for i, form in enumerate(forms):
            if form not in self.forms:
                continue
            fdate = date.fromisoformat(recent["filingDate"][i])
            if fdate < cutoff:
                continue
            acc = recent["accessionNumber"][i]
            doc = recent.get("primaryDocument", [""] * len(forms))[i]
            items_str = (recent.get("items", [""] * len(forms))[i] or "")
            codes = [c.strip() for c in items_str.split(",") if c.strip()]
            tags = sorted({t for c in codes for t in self.item_tags.get(c, [])})
            accepted = recent.get("acceptanceDateTime", [None] * len(forms))[i]
            published = (datetime.fromisoformat(accepted.replace("Z", "+00:00")) if accepted
                         else datetime(fdate.year, fdate.month, fdate.day, tzinfo=timezone.utc))
            desc = recent.get("primaryDocDescription", [""] * len(forms))[i] or ""
            title = f"{form} {ticker} {fdate.isoformat()}" + (f" — item {items_str}" if items_str else "") \
                + (f" ({desc})" if desc else "")
            out.append(NewsItem(
                title=title,
                url=ARCHIVE_URL.format(cik=cik, acc=acc.replace("-", ""), doc=doc),
                source=self.name, kind="filing", published_at=published, fetched_at=now,
                ticker=ticker, market=market, form_type=form, tags=tags,
            ))
        return out
