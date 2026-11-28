"""Provider berita RSS (feedparser)."""

from __future__ import annotations

from datetime import datetime, timezone

import feedparser

from aldef.core.timeutil import utcnow
from aldef.providers.base import NewsItem, NewsProvider, ProviderError
from aldef.providers.http import HttpClient


def _published(entry) -> datetime | None:
    t = entry.get("published_parsed") or entry.get("updated_parsed")
    if not t:
        return None
    return datetime(*t[:6], tzinfo=timezone.utc)  # feedparser menormalkan ke UTC


class RssProvider(NewsProvider):
    def __init__(self, name: str, url_template: str, http: HttpClient | None = None):
        self.name = name
        self.url_template = url_template
        self.http = http or HttpClient()

    def fetch(self, ticker: str, market: str) -> list[NewsItem]:
        url = self.url_template.format(ticker=ticker)
        resp = self.http.get(url)
        feed = feedparser.parse(resp.content)
        if feed.bozo and not feed.entries:
            raise ProviderError(f"RSS tidak valid dari {self.name}: {feed.get('bozo_exception')}")
        now = utcnow()
        items = []
        for e in feed.entries:
            link = e.get("link")
            title = (e.get("title") or "").strip()
            if not link or not title:
                continue
            items.append(NewsItem(title=title, url=link, source=self.name, kind="rss",
                                  published_at=_published(e), fetched_at=now, ticker=ticker, market=market,
                                  summary=(e.get("summary") or "")[:1000]))
        return items
