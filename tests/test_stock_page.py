"""Halaman detail saham: pencarian ticker, halaman, API chart, tombol Analisa, file statis, CSP."""

import re
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from aldef.core import repo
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
    r = client.post("/saham/BRKO/analisa", data={"csrf": csrf_of(page)})
    assert r.status_code == 200 and "Analisa selesai: BUY" in r.text
    assert repo.list_recommendations(svc.engine, ticker="BRKO")


def test_static_assets(client):
    js = client.get("/static/js/saham.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    lib = client.get("/static/vendor/lightweight-charts-5.3.0/lightweight-charts.standalone.production.js")
    assert lib.status_code == 200 and "LightweightCharts" in lib.text
    assert client.get("/static/vendor/lightweight-charts-5.3.0/LICENSE").status_code == 200
    assert client.get("/static/../app.py").status_code == 404
