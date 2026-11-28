"""Modul news: kumpulkan berita (RSS) & filing resmi, tagging kata kunci, sentimen kamus.

- Tag & sentimen murni pencocokan kata (word boundary, tidak peka huruf besar) — tanpa AI.
- Hanya item dalam `lookback_hours` yang dinilai; item tanpa tanggal tidak dinilai (tidak ditebak).
- Suspensi yang bisa memblokir hanya dari sumber RESMI (filing/keterbukaan informasi);
  tag suspensi dari RSS sekadar informasi.
- Jika semua sumber gagal → freshness MISSING, suspended = None (tidak diketahui).
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache

from sqlalchemy.engine import Engine

from aldef.core import repo, schema
from aldef.core.config import NewsConfig
from aldef.core.models import Freshness, RuleResult, Source
from aldef.core.rules import check, flag
from aldef.core.timeutil import utcnow
from aldef.providers.base import NewsItem, NewsProvider, ProviderError

REGION = {"NASDAQ": "US", "NYSE": "US", "IDX": "ID"}


@lru_cache(maxsize=2048)
def _pattern(word: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + re.escape(word) + r"(?!\w)", re.IGNORECASE)


def tag_text(text: str, tags: dict[str, list[str]]) -> list[str]:
    return sorted(tag for tag, words in tags.items() if any(_pattern(w).search(text) for w in words))


_NAME_SUFFIXES = re.compile(
    r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|holdings?|group|tbk|pt|persero|"
    r"the|class [a-z]|common stock|ordinary shares?)\b\.?", re.IGNORECASE)
_GENERIC_WORDS = {"bank", "indonesia", "international", "global", "american", "united", "national", "first",
                  "general", "energy", "resources", "technologies", "technology", "financial", "capital",
                  "industries", "sukses", "makmur", "tambang", "aneka"}


def aliases_for(ticker: str, name: str | None) -> list[str]:
    """Alias untuk filter relevansi: ticker dasar + nama perusahaan bersih + kata pertama yang khas."""
    base = ticker.upper().removesuffix(".JK").replace("-", ".")
    out = [base]
    if name:
        clean = re.sub(r"\(.*?\)", " ", name)
        clean = _NAME_SUFFIXES.sub(" ", clean)
        clean = re.sub(r"[,\.]", " ", clean)
        clean = re.sub(r"\s+", " ", clean).strip(" -&")
        if len(clean) >= 3:
            out.append(clean)
        first = clean.split(" ")[0] if clean else ""
        if len(first) >= 4 and first.lower() not in _GENERIC_WORDS:
            out.append(first)
    return list(dict.fromkeys(out))


def is_relevant(text: str, aliases: list[str]) -> bool:
    for a in aliases:
        if a.isupper() and len(a) <= 5:
            # ticker: wajib huruf besar persis (hindari 'V', 'KO' cocok dengan kata biasa)
            if re.search(r"(?<![\w$])\$?" + re.escape(a) + r"(?!\w)", text):
                return True
        elif _pattern(a).search(text):
            return True
    return False


def sentiment_points(text: str, positive: list[str], negative: list[str]) -> int:
    pos = sum(len(_pattern(w).findall(text)) for w in positive)
    neg = sum(len(_pattern(w).findall(text)) for w in negative)
    return pos - neg


@dataclass
class ScoredItem:
    item: NewsItem
    tags: list[str]
    sentiment: int | None


@dataclass
class NewsAssessment:
    ticker: str
    market: str
    score: float
    rules: list[RuleResult]
    items: list[ScoredItem]
    tags: list[str]
    suspended: bool | None
    net_sentiment: int | None
    freshness: Freshness
    sources: list[Source] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def assess(ticker: str, market: str, results: dict[str, list[NewsItem] | Exception], cfg: NewsConfig,
           now: datetime, aliases: list[str] | None = None) -> NewsAssessment:
    """Fungsi murni: hasil per sumber (list item atau Exception) → penilaian."""
    cutoff = now - timedelta(hours=cfg.lookback_hours)
    ok_sources = [name for name, r in results.items() if not isinstance(r, Exception)]
    errors = [f"{name}: {r}" for name, r in results.items() if isinstance(r, Exception)]
    use_filter = cfg.relevance_filter and bool(aliases)

    seen: set[str] = set()
    scored: list[ScoredItem] = []
    undated = irrelevant = 0
    for name in ok_sources:
        for it in results[name]:
            if it.url in seen:
                continue
            seen.add(it.url)
            if it.published_at is None:
                undated += 1
                continue
            if it.published_at < cutoff:
                continue
            text = f"{it.title} {it.summary}"
            if use_filter and it.kind != "filing" and not is_relevant(text, aliases):
                irrelevant += 1
                continue
            tags = sorted(set(tag_text(text, cfg.tags)) | set(it.tags))
            sent = sentiment_points(text, cfg.sentiment.positive, cfg.sentiment.negative) \
                if cfg.sentiment_enabled else None
            it.tags = tags
            scored.append(ScoredItem(it, tags, sent))
    scored.sort(key=lambda s: s.item.published_at, reverse=True)

    official_susp = [s for s in scored if s.item.kind == "filing" and
                     ({"suspension", "delisting"} & set(s.tags))]
    official_ok = any(name for name in ok_sources if name in ("sec_edgar", "idx_disclosure_manual"))
    if official_susp:
        suspended: bool | None = True
    elif official_ok:
        suspended = False
    else:
        suspended = None

    net = sum(s.sentiment for s in scored if s.sentiment is not None) if cfg.sentiment_enabled else None
    if suspended:
        score = cfg.score.official_suspension
    elif net is None:
        score = cfg.score.neutral
    else:
        score = max(0.0, min(100.0, cfg.score.neutral + cfg.score.per_point * net))

    freshness = Freshness.OK if ok_sources else Freshness.MISSING
    filt = f"; {irrelevant} item tidak menyebut {aliases} diabaikan" if use_filter and irrelevant else ""
    rules = [
        check("news_sources_available", len(ok_sources), ">=", 1,
              message=f"sumber berhasil: {ok_sources or '-'}; gagal: {len(errors)}{filt}"),
        flag("no_official_suspension", suspended is not True,
             value=[s.item.url for s in official_susp] or suspended,
             message="tidak ada suspensi/delisting dari sumber resmi" if suspended is not None
             else "status suspensi tidak diketahui (tidak ada sumber resmi yang berhasil) [data missing]"),
    ]
    if cfg.sentiment_enabled:
        rules.append(check("sentiment_not_negative", net, ">=", 0,
                           message=f"sentimen kamus bersih dari {len(scored)} item {cfg.lookback_hours} jam terakhir"))
    if undated:
        rules.append(flag("items_dated", False, value=undated,
                          message=f"{undated} item tanpa tanggal tidak dinilai"))
    sources = [Source(provider=s.item.source, as_of=s.item.published_at, url=s.item.url,
                      note=",".join(s.tags) or None) for s in scored]
    all_tags = sorted({t for s in scored for t in s.tags})
    return NewsAssessment(ticker, market, round(score, 2), rules, scored, all_tags, suspended, net,
                          freshness, sources, errors)


# --- provider wiring & persistence ---------------------------------------------------
def build_providers(cfg: NewsConfig, market: str, root) -> list[NewsProvider]:
    from aldef.providers.http import HttpClient
    from aldef.providers.rss import RssProvider

    if not cfg.enabled:
        return []
    region = REGION[market]
    http = HttpClient(pause_seconds=0.5)
    providers: list[NewsProvider] = [RssProvider(f.name, f.url, http) for f in cfg.feeds.get(region, [])]
    if region == "US" and cfg.edgar.enabled:
        ua = os.environ.get("EDGAR_USER_AGENT", "").strip()
        if ua:
            from aldef.providers.sec_edgar import EdgarProvider

            providers.append(EdgarProvider(ua, cfg.edgar.forms, cfg.edgar.lookback_days, cfg.edgar.item_tags,
                                           cfg.edgar.request_pause_seconds))
        else:
            providers.append(_Unavailable("sec_edgar", "EDGAR_USER_AGENT belum di-set di .env"))
    if region == "ID" and cfg.idx_disclosure.enabled:
        from pathlib import Path

        from aldef.providers.idx_disclosure import IdxManualDisclosureProvider

        p = Path(cfg.idx_disclosure.manual_file)
        providers.append(IdxManualDisclosureProvider(p if p.is_absolute() else Path(root) / p))
    return providers


class _Unavailable(NewsProvider):
    def __init__(self, name: str, reason: str):
        self.name, self.reason = name, reason

    def fetch(self, ticker, market):
        raise ProviderError(self.reason)


def url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def save_items(engine: Engine | None, items: list[ScoredItem]) -> None:
    if engine is None or not items:
        return
    with engine.begin() as conn:
        for s in items:
            it = s.item
            repo.upsert(conn, schema.news_items, dict(
                url_hash=url_hash(it.url), ticker=it.ticker, market=it.market, kind=it.kind,
                source=it.source[:100], url=it.url, title=it.title, published_at=it.published_at,
                fetched_at=it.fetched_at, tags=s.tags, sentiment=s.sentiment,
            ), keys=["url_hash", "ticker"])


def gather_and_assess(ticker: str, market: str, cfg: NewsConfig, providers: list[NewsProvider], *,
                      engine: Engine | None = None, events=None, run_id: str | None = None,
                      now: datetime | None = None, aliases: list[str] | None = None) -> NewsAssessment:
    now = now or utcnow()
    results: dict[str, list[NewsItem] | Exception] = {}
    for p in providers:
        try:
            results[p.name] = p.fetch(ticker, market)
        except (ProviderError, ValueError) as exc:
            results[p.name] = exc
            if events:
                events.log("news_source_error", "WARNING", run_id=run_id, ticker=ticker, source=p.name,
                           error=str(exc))
    a = assess(ticker, market, results, cfg, now, aliases)
    save_items(engine, a.items)
    for name, r in results.items():
        repo.record_fetch(engine, provider=name, dataset="news", ticker=ticker, as_of=now, fetched_at=now,
                          freshness="missing" if isinstance(r, Exception) else "ok",
                          row_count=0 if isinstance(r, Exception) else len(r),
                          note=str(r) if isinstance(r, Exception) else None, run_id=run_id)
    if events:
        events.log("news_assessed", run_id=run_id, ticker=ticker, score=a.score, tags=a.tags,
                   suspended=a.suspended, items=len(a.items), errors=a.errors)
    return a
