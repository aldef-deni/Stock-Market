"""Halaman detail saham: pencarian ticker, halaman, API chart, tombol Analisa, file statis, CSP."""

import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from aldef.core import repo
from aldef.core.calendars import for_market
from aldef.pipeline.runner import run_market
from aldef.web import stock
from aldef.web.app import create_app
from tests.test_web import PW, csrf_of, login

UTC = timezone.utc
NOW = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)


@pytest.fixture()
def svc(make_svc_factory, dash_env):
    from tests.test_pipeline import frames
    s = make_svc_factory(NOW, frames=frames())
    cache = s.cfg.data_dir / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "symbols_NASDAQ.csv").write_text("ticker,name,exchange,is_etf\nBRKO,Breakout Corp,NASDAQ,False\n"
                                              "ANT,Ant Holdings,NASDAQ,False\nAAPL,Apple Inc.,NASDAQ,False\n",
                                              encoding="utf-8")
    (cache / "symbols_NYSE.csv").write_text("ticker,name,exchange,is_etf\nKO,Coca-Cola,NYSE,False\n", encoding="utf-8")
    return s


@pytest.fixture()
def client(svc):
    return TestClient(create_app(svc.cfg, svc.engine, https_only=False, services=svc))


# --- pencarian -----------------------------------------------------------------------------
def test_resolve(svc):
    assert stock.resolve(svc, "ANTM") == stock.Resolved("ANTM.JK", "IDX")      # IDX tanpa .JK
    assert stock.resolve(svc, "antm.jk") == stock.Resolved("ANTM.JK", "IDX")
    assert stock.resolve(svc, "AAPL") == stock.Resolved("AAPL", "NASDAQ")
    assert stock.resolve(svc, "ANT") == stock.Resolved("ANT", "NASDAQ")        # bukan ANTM
    assert stock.resolve(svc, " ko ") == stock.Resolved("KO", "NYSE")


def test_resolve_unknown_gives_suggestions(svc):
    with pytest.raises(stock.TickerNotFound) as ei:
        stock.resolve(svc, "AN")
    tickers = [s["ticker"] for s in ei.value.suggestions]
    assert "ANT" in tickers and "ANTM.JK" in tickers


@pytest.mark.parametrize("bad", ["", "<script>", "A" * 30, "../etc"])
def test_resolve_rejects_garbage(svc, bad):
    with pytest.raises(stock.TickerNotFound):
        stock.resolve(svc, bad)


# --- halaman --------------------------------------------------------------------------------
def test_page_requires_login(client):
    assert client.get("/saham/BRKO", follow_redirects=False).status_code == 303
    assert client.get("/api/saham/BRKO/chart").status_code == 401


def test_page_renders(client, svc):
    run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])  # rekomendasi untuk riwayat & marker
    login(client)
    r = client.get("/saham/BRKO")
    assert r.status_code == 200
    html = r.text
    assert "BRKO" in html and "Breakout Corp" in html and "Evaluasi setup" in html
    assert "breakout_volume" in html and "TERPICU" in html               # sinyal frame uji terpicu
    assert 'data-src="/api/saham/BRKO/chart"' in html
    assert "Riwayat rekomendasi" in html and "BUY" in html
    # CSP: tidak ada inline script — semua script dari file /static
    scripts = re.findall(r"<script([^>]*)>", html)
    assert scripts and all('src="/static/' in s for s in scripts)


def test_lowercase_redirects(client):
    login(client)
    r = client.get("/saham/brko", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/saham/BRKO"


def test_unknown_ticker_404(client):
    login(client)
    assert client.get("/saham/ZZZZQ").status_code == 404


def test_search(client):
    login(client)
    r = client.get("/cari?q=antm", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/saham/ANTM.JK"
    r2 = client.get("/cari?q=AN")
    assert r2.status_code == 200 and "Mungkin maksud Anda" in r2.text and "/saham/ANT" in r2.text
    assert 'action="/cari"' in client.get("/").text                     # kotak cari di navigasi


def test_chart_api(client, svc):
    run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])
    login(client)
    d = client.get("/api/saham/BRKO/chart").json()
    assert d["ticker"] == "BRKO" and d["currency"] == "USD" and d["freshness"] == "ok"
    assert len(d["candles"]) > 300 and set(d["candles"][0]) == {"time", "open", "high", "low", "close"}
    assert len(d["volume"]) == len(d["candles"])
    assert d["ema200"] and d["rsi"] and d["macd_hist"]
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", c["time"]) for c in d["candles"][:5])
    assert any(m["kind"] == "rec" and m["action"] == "BUY" for m in d["markers"])
    assert {l["kind"] for l in d["levels"]} == {"entry", "stop", "target"}   # setup terpicu → level


def test_analyze_button(client, svc):
    login(client)
    page = client.get("/saham/BRKO").text
    assert client.post("/saham/BRKO/analisa", data={"csrf": "palsu"}).status_code == 403
    r = client.post("/saham/BRKO/analisa", data={"csrf": csrf_of(page)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/saham/BRKO#hasil-analisa"
    html = client.get("/saham/BRKO").text
    assert 'id="hasil-analisa"' in html and "Hasil analisa" in html
    assert "BUY — rekomendasi PENDING" in html and "Buka rekomendasi" in html and "/laporan/" in html
    rec = repo.list_recommendations(svc.engine, ticker="BRKO")[0]
    assert f"/recs/{rec['id']}" in html
    assert 'id="hasil-analisa"' not in client.get("/saham/BRKO").text   # tampil sekali saja


def test_analyze_no_signal_explains_why(make_svc_factory, dash_env):
    from tests.test_pipeline import frames
    s = make_svc_factory(NOW, frames=frames())
    cache = s.cfg.data_dir / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "symbols_NASDAQ.csv").write_text("ticker,name,exchange,is_etf\nFLAT,Flat Inc,NASDAQ,False\n",
                                              encoding="utf-8")
    (cache / "symbols_NYSE.csv").write_text("ticker,name,exchange,is_etf\n", encoding="utf-8")
    c = TestClient(create_app(s.cfg, s.engine, https_only=False, services=s))
    login(c)
    html = c.post("/saham/FLAT/analisa", data={"csrf": csrf_of(c.get("/saham/FLAT").text)}).text  # ikut redirect
    assert "Tidak ada rekomendasi untuk saat ini" in html and "belum terpicu" in html
    assert "Aturan setup" in html
    assert "0 item relevan" in html


def test_static_assets(client):
    js = client.get("/static/js/saham.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    lib = client.get("/static/vendor/lightweight-charts-5.3.0/lightweight-charts.standalone.production.js")
    assert lib.status_code == 200 and "LightweightCharts" in lib.text
    assert client.get("/static/vendor/lightweight-charts-5.3.0/LICENSE").status_code == 200
    assert client.get("/static/../app.py").status_code == 404


def test_new_listing_explained(make_svc_factory, dash_env):
    """Saham baru IPO (6 sesi): kartu setup menjelaskan histori kurang, bukan 'data missing/stale'."""
    import pandas as pd
    from tests.test_pipeline import frames
    f = frames()
    idx = pd.bdate_range("2026-11-20", "2026-11-30")
    f["NEWC"] = pd.DataFrame({"open": 80.0, "high": 95.0, "low": 79.0, "close": 90.0, "volume": 5e6}, index=idx)
    s = make_svc_factory(NOW, frames=f)
    cache = s.cfg.data_dir / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "symbols_NASDAQ.csv").write_text("ticker,name,exchange,is_etf\nNEWC,New Listing Co,NASDAQ,False\n",
                                              encoding="utf-8")
    (cache / "symbols_NYSE.csv").write_text("ticker,name,exchange,is_etf\n", encoding="utf-8")
    c = TestClient(create_app(s.cfg, s.engine, https_only=False, services=s))
    login(c)
    html = c.get("/saham/NEWC").text
    assert "baru listing" in html and "Butuh minimal" in html and "51 sesi" in html and "201 sesi" in html
    assert "[belum bisa dihitung]" in html and "[data missing/stale]" not in html


def test_valuation_card(make_svc_factory, dash_env):
    from tests.test_pipeline import frames
    s = make_svc_factory(NOW, frames=frames())
    s.fundamentals_fn = lambda t, m: {"pe": 12.5, "forward_pe": 11.0, "pb": 2.1, "ps": 3.3, "market_cap": 5e9,
                                      "roe": 0.15, "debt_to_equity": 80.0, "profit_margin": 0.2,
                                      "sector": "Technology", "provider": "fake"}
    cache = s.cfg.data_dir / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "symbols_NASDAQ.csv").write_text("ticker,name,exchange,is_etf\nBRKO,Breakout Corp,NASDAQ,False\n", encoding="utf-8")
    (cache / "symbols_NYSE.csv").write_text("ticker,name,exchange,is_etf\n", encoding="utf-8")
    c = TestClient(create_app(s.cfg, s.engine, https_only=False, services=s))
    login(c)
    html = c.get("/saham/BRKO").text
    assert "<h2>Valuasi</h2>" in html and "Skor valuasi" in html and "val_pe_max" in html
    assert "12.50" in html and "5.00 M" in html          # P/E dan kapitalisasi pasar ringkas


def test_macro_section_on_stock_page(client, svc):
    from aldef.core import schema
    login(client)
    rules = [{"rule": "macro_cpi_yoy_max", "passed": False, "value": 4.08, "op": "<=", "threshold": 3.5, "message": "x"}]
    with svc.engine.begin() as conn:
        conn.execute(schema.market_regimes.insert().values(
            run_id=None, market="NASDAQ", as_of=NOW, regime="NEUTRAL", score=50.0, rules=rules, sources=[],
            created_at=NOW))
    html = client.get("/saham/BRKO").text
    assert "<h3>Makroekonomi</h3>" in html and "Inflasi AS terkendali" in html and "4.08" in html


def test_bearish_card_and_options_link(client):
    login(client)
    html = client.get("/saham/BRKO").text
    assert "Peringatan bearish (investor)" in html and 'id="peringatan-bearish"' in html
    assert 'href="/saham/BRKO/opsi"' in html


def test_options_page_renders_strategies(client, svc):
    from tests.test_options import chain

    login(client)
    spot = float(svc.md.daily("BRKO", "NASDAQ", for_market("NASDAQ", svc.cfg.settings)).df["close"].iloc[-1])
    svc.options_fn = lambda t: chain(spot=spot, expiry=NOW.date() + timedelta(days=35), ticker=t)
    html = client.get("/saham/BRKO/opsi").text
    for label in ("Iron condor", "Bear call spread", "Bear put spread", "Max loss / kontrak", "Breakeven"):
        assert label in html, label
    assert "tidak mengirim order" in html


def test_options_page_idx_and_provider_error(client, svc):
    login(client)
    (svc.cfg.data_dir / "idx_emiten.csv").write_text("ticker,name,sector\nBBRI.JK,Bank Rakyat,Finance\n",
                                                     encoding="utf-8")

    def boom(t):
        raise RuntimeError("down")

    svc.options_fn = boom
    r = client.get("/saham/BRKO/opsi")
    assert r.status_code == 200 and "Option chain gagal diambil" in r.text
    from aldef.web import stock as st
    ctx = st.options_context(svc, "BBRI.JK", "IDX")
    assert not ctx["available"] and "hanya tersedia untuk saham AS" in ctx["error"]
