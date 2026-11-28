"""Daftar simbol (Nasdaq Trader, CSV IDX) dan modul IPO."""

from datetime import date

import pandas as pd
import pytest
import sqlalchemy as sa

from aldef.core import schema
from aldef.modules import ipo
from aldef.providers.base import IpoRecord, ProviderError
from aldef.providers.idx_symbols import IdxCsvSymbols
from aldef.providers.ipo_calendar import IdxIpoCsv, parse_nasdaq_calendar
from aldef.providers.nasdaqtrader import parse_nasdaq_listed, parse_other_listed

NASDAQ_TXT = """Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N
QQQ|Invesco QQQ Trust, Series 1|G|N|N|100|Y|N
ZXZZT|NASDAQ TEST STOCK|G|Y|N|100|N|N
File Creation Time: 1128202608:31|||||||
"""

OTHER_TXT = """ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
KO|Coca-Cola Company (The) Common Stock|N|KO|N|100|N|KO
BRK.B|Berkshire Hathaway Inc. Class B|N|BRK.B|N|100|N|BRK=B
JPM$C|JPMorgan Chase Pfd C|N|JPMpC|N|100|N|JPM-C
SPY|SPDR S&P 500 ETF Trust|P|SPY|Y|100|N|SPY
NTEST|NYSE TEST|N|NTEST|N|100|Y|NTEST
File Creation Time: 1128202608:31||||||
"""


def test_parse_nasdaq_listed():
    df = parse_nasdaq_listed(NASDAQ_TXT)
    assert df["ticker"].tolist() == ["AAPL", "QQQ"]  # test issue dibuang
    assert df.set_index("ticker").loc["QQQ", "is_etf"]
    assert (df["exchange"] == "NASDAQ").all()


def test_parse_other_listed_filters_nyse():
    df = parse_other_listed(OTHER_TXT, "N")
    assert df["ticker"].tolist() == ["BRK-B", "KO"]  # format Yahoo; preferen ($) & Arca & test dibuang
    assert (df["exchange"] == "NYSE").all()


def test_parse_unknown_format():
    with pytest.raises(ProviderError):
        parse_nasdaq_listed("foo|bar\n1|2\n")


def test_idx_csv_symbols(cfg):
    df = IdxCsvSymbols(cfg.root / "data" / "idx_emiten.csv").symbols("IDX")
    assert set(cfg.watchlist.IDX) <= set(df["ticker"])
    assert df.set_index("ticker").loc["BBRI.JK", "sector"] == "Financial Services"


def test_idx_csv_rejects_without_suffix(tmp_path):
    f = tmp_path / "e.csv"
    f.write_text("ticker,name\nBBRI,Bank\n", encoding="utf-8")
    with pytest.raises(ProviderError):
        IdxCsvSymbols(f).symbols()


# --- IPO --------------------------------------------------------------------------------
def test_parse_nasdaq_ipo_calendar():
    payload = {"data": {
        "priced": {"rows": [
            {"proposedTickerSymbol": "NEWC", "companyName": "NewCo Inc", "proposedExchange": "NASDAQ Global",
             "proposedSharePrice": "18.00", "pricedDate": "11/20/2026"},
            {"proposedTickerSymbol": "NYCO", "companyName": "NY Co", "proposedExchange": "NYSE",
             "proposedSharePrice": "$22.50", "pricedDate": "11/21/2026"},
            {"proposedTickerSymbol": "AMX", "companyName": "Amex Co", "proposedExchange": "NYSE American",
             "proposedSharePrice": "5", "pricedDate": "11/21/2026"},
        ]},
        "upcoming": {"upcomingTable": {"rows": [
            {"proposedTickerSymbol": "SOON", "companyName": "Soon", "proposedExchange": "NASDAQ Capital",
             "proposedSharePrice": "10.00-12.00", "expectedPriceDate": "12/03/2026"}]}},
    }}
    recs = parse_nasdaq_calendar(payload)
    assert [(r.ticker, r.market, r.status) for r in recs] == [
        ("NEWC", "NASDAQ", "priced"), ("NYCO", "NYSE", "priced"), ("SOON", "NASDAQ", "upcoming")]
    assert recs[1].offer_price == 22.5 and recs[0].listing_date == date(2026, 11, 20)
    assert recs[2].offer_price == 10.0


def test_parse_nasdaq_ipo_calendar_empty():
    assert parse_nasdaq_calendar({"data": None}) == []


def _ipo_bars(n, start="2026-10-01"):
    idx = pd.bdate_range(start, periods=n)
    close = [10.0 + i for i in range(n)]
    return pd.DataFrame({"open": [10.0] * n, "high": close, "low": close, "close": close,
                         "volume": [1000.0 * (i + 1) for i in range(n)]}, index=idx)


def test_listing_stats_from_offer_price():
    rec = IpoRecord("NEWC", "NASDAQ", "NewCo", date(2026, 10, 1), 8.0, "priced", "test")
    s = ipo.listing_stats(rec, _ipo_bars(25))
    assert s.base == "offer_price"
    assert s.ret_d1 == pytest.approx(25.0)    # 10/8 - 1
    assert s.ret_d5 == pytest.approx(75.0)    # 14/8 - 1
    assert s.ret_d20 == pytest.approx(262.5)  # 29/8 - 1
    assert s.avg_volume == pytest.approx(10_500)  # rata-rata 1000..20000


def test_listing_stats_not_enough_sessions():
    rec = IpoRecord("NEWC", "NASDAQ", "NewCo", date(2026, 10, 1), 8.0, "priced", "test")
    s = ipo.listing_stats(rec, _ipo_bars(3))
    assert s.ret_d1 is not None and s.ret_d5 is None and s.ret_d20 is None


def test_listing_stats_without_offer_uses_first_open():
    rec = IpoRecord("ABCD.JK", "IDX", "ABCD", date(2026, 10, 1), None, "listed", "test")
    s = ipo.listing_stats(rec, _ipo_bars(5))
    assert s.base == "first_open" and s.ret_d1 == 0.0 and "basis" in s.note


def test_analyze_skips_upcoming_and_handles_errors():
    recs = [IpoRecord("SOON", "NASDAQ", "Soon", date(2026, 12, 3), 10, "upcoming", "t"),
            IpoRecord("FAIL", "NASDAQ", "Fail", date(2026, 10, 1), 10, "priced", "t"),
            IpoRecord("NEWC", "NASDAQ", "NewCo", date(2026, 10, 1), 8, "priced", "t")]

    def fetch(t):
        if t == "FAIL":
            raise ProviderError("boom")
        return _ipo_bars(25)

    out = ipo.analyze(recs, fetch, date(2026, 11, 28))
    assert out[0].note == "belum listing" and "gagal" in out[1].note and out[2].ret_d20 is not None


def test_save_ipo_stats(engine):
    rec = IpoRecord("NEWC", "NASDAQ", "NewCo", date(2026, 10, 1), 8.0, "priced", "test")
    ipo.save_stats(engine, [ipo.listing_stats(rec, _ipo_bars(25))])
    ipo.save_stats(engine, [ipo.listing_stats(rec, _ipo_bars(25))])
    rows = engine.connect().execute(sa.select(schema.ipos)).all()
    assert len(rows) == 1 and rows[0].ret_d1 == pytest.approx(25.0)


def test_idx_ipo_csv(tmp_path):
    f = tmp_path / "ipo.csv"
    f.write_text("ticker,company,listing_date,offer_price,status,url\n"
                 "ABCD.JK,PT ABCD Tbk,2026-11-10,250,listed,https://e-ipo.co.id/x\n", encoding="utf-8")
    recs = IdxIpoCsv(f).calendar()
    assert recs[0].offer_price == 250 and recs[0].listing_date == date(2026, 11, 10)
