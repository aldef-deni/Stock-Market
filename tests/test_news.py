"""Modul news: tagging, sentimen kamus, suspensi resmi, sumber gagal, EDGAR parsing, CSV IDX."""

from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from aldef.core import schema
from aldef.core.models import Freshness
from aldef.modules import news
from aldef.providers.base import NewsItem, ProviderError
from aldef.providers.idx_disclosure import IdxManualDisclosureProvider
from aldef.providers.sec_edgar import EdgarProvider

UTC = timezone.utc
NOW = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)


def item(title, hours_ago=1, kind="rss", source="yahoo_finance", url=None, tags=None):
    return NewsItem(title=title, url=url or f"https://example.com/{abs(hash(title))}", source=source, kind=kind,
                    published_at=NOW - timedelta(hours=hours_ago), fetched_at=NOW, ticker="AAPL",
                    market="NASDAQ", tags=list(tags or []))


def test_tagging_word_boundary(cfg):
    tags = cfg.news.tags
    assert news.tag_text("Apple announces $90B share repurchase and dividend hike", tags) == ["buyback", "dividend"]
    assert news.tag_text("BBRI bagikan dividen interim", tags) == ["dividend"]
    assert news.tag_text("Emiten umumkan rights issue (HMETD)", tags) == ["rights_issue"]
    assert news.tag_text("Bursa umumkan suspensi perdagangan saham XYZ", tags) == ["suspension"]
    assert news.tag_text("Akuisisi anak usaha rampung", tags) == ["merger"]
    assert news.tag_text("Earningsville city news", tags) == []  # bukan kata utuh


def test_sentiment_points(cfg):
    s = cfg.news.sentiment
    assert news.sentiment_points("Apple beats estimates, record revenue", s.positive, s.negative) == 2
    assert news.sentiment_points("Shares plunge after downgrade and lawsuit", s.positive, s.negative) == -3
    assert news.sentiment_points("Laba naik, saham melonjak", s.positive, s.negative) == 2


def test_assess_positive_news_scores_above_neutral(cfg):
    a = news.assess("AAPL", "NASDAQ", {"yahoo_finance": [item("Apple beats estimates on record iPhone sales")]},
                    cfg.news, NOW)
    assert a.score == 60.0 and a.net_sentiment == 2
    assert a.freshness == Freshness.OK
    assert a.sources[0].url.startswith("https://")
    assert a.suspended is None  # tidak ada sumber resmi


def test_assess_negative_news(cfg):
    a = news.assess("AAPL", "NASDAQ", {"yahoo_finance": [item("Apple shares plunge on downgrade")]}, cfg.news, NOW)
    assert a.score == 40.0
    assert "sentiment_not_negative" in [r.rule for r in a.rules if not r.passed]


def test_old_items_ignored(cfg):
    a = news.assess("AAPL", "NASDAQ", {"y": [item("Apple beats", hours_ago=100)]}, cfg.news, NOW)
    assert a.items == [] and a.score == 50.0


def test_undated_items_not_scored(cfg):
    it = item("Apple beats")
    it.published_at = None
    a = news.assess("AAPL", "NASDAQ", {"y": [it]}, cfg.news, NOW)
    assert a.items == []
    assert any(r.rule == "items_dated" and not r.passed for r in a.rules)


def test_rss_suspension_is_informational_only(cfg):
    a = news.assess("AAPL", "NASDAQ", {"yahoo_finance": [item("Rumor of trading halt at XYZ")],
                                       "sec_edgar": []}, cfg.news, NOW)
    assert "suspension" in a.tags
    assert a.suspended is False  # sumber resmi berhasil dan tidak ada suspensi resmi


def test_official_suspension_detected(cfg):
    filing = item("Penghentian sementara perdagangan saham", kind="filing", source="idx_disclosure_manual")
    a = news.assess("XYZ.JK", "IDX", {"idx_disclosure_manual": [filing]}, cfg.news, NOW)
    assert a.suspended is True
    assert a.score == 0
    assert any(r.rule == "no_official_suspension" and not r.passed for r in a.rules)


def test_edgar_delisting_tag_counts_as_official(cfg):
    filing = item("8-K XYZ item 3.01", kind="filing", source="sec_edgar", tags=["delisting"])
    a = news.assess("XYZ", "NYSE", {"sec_edgar": [filing]}, cfg.news, NOW)
    assert a.suspended is True


def test_all_sources_failed_is_missing(cfg):
    a = news.assess("AAPL", "NASDAQ", {"yahoo_finance": ProviderError("HTTP 429"),
                                       "sec_edgar": ProviderError("no UA")}, cfg.news, NOW)
    assert a.freshness == Freshness.MISSING
    assert a.suspended is None
    assert len(a.errors) == 2
    assert not next(r for r in a.rules if r.rule == "news_sources_available").passed


def test_sentiment_disabled(cfg):
    ncfg = cfg.news.model_copy(update={"sentiment_enabled": False})
    a = news.assess("AAPL", "NASDAQ", {"y": [item("Apple shares plunge")]}, ncfg, NOW)
    assert a.score == 50.0 and a.net_sentiment is None
    assert "sentiment_not_negative" not in [r.rule for r in a.rules]


def test_duplicate_urls_deduped(cfg):
    i1 = item("Apple beats", url="https://x/1")
    i2 = item("Apple beats", url="https://x/1", source="other")
    a = news.assess("AAPL", "NASDAQ", {"a": [i1], "b": [i2]}, cfg.news, NOW)
    assert len(a.items) == 1


def test_save_items_upsert(cfg, engine):
    a = news.assess("AAPL", "NASDAQ", {"y": [item("Apple beats", url="https://x/1")]}, cfg.news, NOW)
    news.save_items(engine, a.items)
    news.save_items(engine, a.items)
    rows = engine.connect().execute(sa.select(schema.news_items)).all()
    assert len(rows) == 1 and rows[0].url == "https://x/1" and rows[0].tags == []


# --- EDGAR parsing (tanpa jaringan) ----------------------------------------------------
def test_edgar_requires_contact_user_agent():
    with pytest.raises(ValueError):
        EdgarProvider("aldef-market", ["8-K"])


def test_edgar_parse_recent(cfg):
    p = EdgarProvider("Tester tester@example.com", ["8-K"], lookback_days=7, item_tags=cfg.news.edgar.item_tags)
    recent = {
        "form": ["8-K", "10-Q", "8-K", "8-K"],
        "filingDate": ["2026-11-27", "2026-11-26", "2026-11-01", "2026-11-25"],
        "accessionNumber": ["0000320193-26-000101", "0000320193-26-000100", "0000320193-26-000090",
                            "0000320193-26-000099"],
        "primaryDocument": ["a8k.htm", "q.htm", "old.htm", "b8k.htm"],
        "items": ["2.02,9.01", "", "8.01", "3.01"],
        "acceptanceDateTime": ["2026-11-27T16:30:12.000Z", "2026-11-26T16:00:00.000Z",
                               "2026-11-01T12:00:00.000Z", "2026-11-25T20:00:00.000Z"],
        "primaryDocDescription": ["8-K", "10-Q", "8-K", "8-K"],
    }
    items = p.parse_recent("AAPL", "NASDAQ", 320193, recent, today=date(2026, 11, 28))
    assert [i.url for i in items] == [
        "https://www.sec.gov/Archives/edgar/data/320193/000032019326000101/a8k.htm",
        "https://www.sec.gov/Archives/edgar/data/320193/000032019326000099/b8k.htm",
    ]
    assert items[0].tags == ["earnings"] and items[1].tags == ["delisting"]
    assert items[0].published_at == datetime(2026, 11, 27, 16, 30, 12, tzinfo=UTC)
    assert all(i.kind == "filing" and i.form_type == "8-K" for i in items)


# --- IDX manual CSV -----------------------------------------------------------------------
def test_idx_manual_csv(tmp_path):
    f = tmp_path / "idx.csv"
    f.write_text("date,ticker,title,url\n"
                 "2026-11-27,BBRI.JK,Pembagian Dividen Interim,https://www.idx.co.id/a.pdf\n"
                 "2026-11-27T15:00:00+07:00,BBCA.JK,Lainnya,https://www.idx.co.id/b.pdf\n", encoding="utf-8")
    items = IdxManualDisclosureProvider(f).fetch("BBRI.JK", "IDX")
    assert len(items) == 1
    assert items[0].published_at == datetime(2026, 11, 26, 17, 0, tzinfo=UTC)  # 00:00 WIB
    assert items[0].kind == "filing"


def test_idx_manual_missing_file(tmp_path):
    with pytest.raises(ProviderError):
        IdxManualDisclosureProvider(tmp_path / "nope.csv").fetch("BBRI.JK", "IDX")


def test_build_providers_without_edgar_ua(cfg, monkeypatch):
    monkeypatch.delenv("EDGAR_USER_AGENT", raising=False)
    provs = news.build_providers(cfg.news, "NASDAQ", cfg.root)
    edgar = [p for p in provs if p.name == "sec_edgar"][0]
    with pytest.raises(ProviderError, match="EDGAR_USER_AGENT"):
        edgar.fetch("AAPL", "NASDAQ")


# --- relevansi --------------------------------------------------------------------------
def test_aliases_for():
    assert news.aliases_for("JNJ", "Johnson & Johnson") == ["JNJ", "Johnson & Johnson", "Johnson"]
    assert news.aliases_for("AAPL", "Apple Inc.") == ["AAPL", "Apple"]
    assert news.aliases_for("BBRI.JK", "Bank Rakyat Indonesia (Persero) Tbk") == ["BBRI", "Bank Rakyat Indonesia"]
    assert news.aliases_for("BRK-B", None) == ["BRK.B"]


def test_is_relevant_ticker_case_sensitive():
    assert news.is_relevant("Why V stock is rising", ["V", "Visa"])
    assert not news.is_relevant("Investors vote v. the board", ["V"])  # 'v' kecil bukan ticker
    assert news.is_relevant("Coca-Cola (KO) beats", ["KO", "Coca-Cola"])
    assert news.is_relevant("Apple unveils new iPhone", ["AAPL", "Apple"])
    assert not news.is_relevant("Healthcare stocks edge higher", ["JNJ", "Johnson & Johnson", "Johnson"])


def test_irrelevant_rss_filtered_but_filings_kept(cfg):
    items = {"yahoo_finance": [item("Healthcare sector stocks surge on record day"),
                               item("Johnson & Johnson beats estimates")],
             "sec_edgar": [item("8-K JNJ item 8.01", kind="filing", source="sec_edgar")]}
    a = news.assess("JNJ", "NYSE", items, cfg.news, NOW, aliases=["JNJ", "Johnson & Johnson", "Johnson"])
    titles = [s.item.title for s in a.items]
    assert "Healthcare sector stocks surge on record day" not in titles
    assert len(a.items) == 2 and a.net_sentiment == 1
    assert "diabaikan" in a.rules[0].message


def test_relevance_filter_can_be_disabled(cfg):
    ncfg = cfg.news.model_copy(update={"relevance_filter": False})
    a = news.assess("JNJ", "NYSE", {"y": [item("Healthcare stocks surge")]}, ncfg, NOW, aliases=["JNJ"])
    assert len(a.items) == 1
