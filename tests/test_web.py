"""Dashboard web: login wajib, fail-closed, kunci login, CSRF, approve/reject, laporan, webhook Telegram."""

import re
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from aldef.core import repo
from aldef.notify import telegram as tg
from aldef.pipeline.runner import run_market
from aldef.web.app import create_app
from tests.test_telegram import OWNER, FakeTelegram

UTC = timezone.utc
NOW = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)
PW = "rahasia-panjang-123"


@pytest.fixture()
def world(make_svc_factory, dash_env):
    from tests.test_pipeline import frames
    svc = make_svc_factory(NOW, frames=frames())
    run = run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])
    fake = FakeTelegram()
    app = create_app(svc.cfg, svc.engine, https_only=False, telegram_client=fake.client(),
                     telegram_env=tg.TelegramEnv("T:T", OWNER, "s" * 32))
    return svc, run, TestClient(app), fake


def csrf_of(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def login(client, password=PW, user="owner"):
    tok = csrf_of(client.get("/login").text)
    return client.post("/login", data={"username": user, "password": password, "csrf": tok}, follow_redirects=False)


def test_pages_require_login(world):
    _, run, c, _ = world
    for path in ("/", "/recs", f"/recs/{run.tickers[0].stored_id}", "/decisions", "/runs", "/laporan"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login", path


def test_healthz_public(world):
    _, _, c, _ = world
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json()["db"] is True


def test_login_and_browse(world):
    svc, run, c, _ = world
    assert login(c).status_code == 303
    home = c.get("/")
    assert home.status_code == 200 and "BRKO" in home.text and "Aldef Stock Market V.1.0" in home.text
    assert "/static/img/aldef-logo.png" in home.text and home.text.count("action=\"/cari\"") == 1
    assert "RISK_ON" in home.text
    rec_id = run.tickers[0].stored_id
    detail = c.get(f"/recs/{rec_id}")
    assert detail.status_code == 200 and "Approve" in detail.text and "trading.close_above_prior_high" in detail.text
    assert c.get("/recs?status=PENDING&market=NASDAQ").status_code == 200
    assert c.get("/recs?status=<script>").status_code == 200  # filter tak dikenal diabaikan
    assert c.get("/runs").status_code == 200 and "premarket" in c.get("/runs").text
    assert c.get("/recs/tidak-ada").status_code == 404


def test_wrong_password_and_lockout(world):
    _, _, c, _ = world
    for _ in range(5):
        assert "salah" in login(c, password="salah").text
    r = login(c)  # password benar tapi IP terkunci
    assert "Terlalu banyak" in r.text
    assert c.get("/", follow_redirects=False).status_code == 303


def test_fail_closed_without_credentials(make_svc_factory, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.setenv("DASHBOARD_USER", "owner")
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "k" * 40)
    svc = make_svc_factory(NOW)
    c = TestClient(create_app(svc.cfg, svc.engine, https_only=False))
    assert c.get("/login").status_code == 503
    assert c.get("/").status_code == 503


def test_weak_password_rejected(make_svc_factory, monkeypatch):
    monkeypatch.setenv("DASHBOARD_USER", "owner")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "pendek")
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "k" * 40)
    svc = make_svc_factory(NOW)
    assert TestClient(create_app(svc.cfg, svc.engine, https_only=False)).get("/login").status_code == 503


def test_approve_via_dashboard(world):
    svc, run, c, _ = world
    login(c)
    rec_id = run.tickers[0].stored_id
    tok = csrf_of(c.get(f"/recs/{rec_id}").text)
    r = c.post(f"/recs/{rec_id}/decide", data={"decision": "approve", "note": "ok", "csrf": tok})
    assert r.status_code == 200 and "Keputusan tersimpan: APPROVED" in r.text
    assert repo.get_recommendation(svc.engine, rec_id)["status"] == "APPROVED"
    assert "dashboard" in c.get("/decisions").text
    # keputusan kedua ditolak
    r2 = c.post(f"/recs/{rec_id}/decide", data={"decision": "reject", "csrf": tok})
    assert "hanya PENDING" in r2.text


def test_decide_requires_csrf(world):
    svc, run, c, _ = world
    login(c)
    rec_id = run.tickers[0].stored_id
    r = c.post(f"/recs/{rec_id}/decide", data={"decision": "approve", "csrf": "palsu"})
    assert r.status_code == 403
    assert repo.get_recommendation(svc.engine, rec_id)["status"] == "PENDING"


def test_login_requires_csrf(world):
    _, _, c, _ = world
    c.get("/login")
    r = c.post("/login", data={"username": "owner", "password": PW, "csrf": "x"}, follow_redirects=False)
    assert r.status_code == 403


def test_reports_listing_and_traversal(world):
    svc, run, c, _ = world
    login(c)
    name = next(p for p in run.report_paths if p.endswith(".html")).replace("\\", "/").rsplit("/", 1)[-1]
    assert name in c.get("/laporan").text
    assert c.get(f"/laporan/{name}").status_code == 200
    assert c.get("/laporan/..%2F..%2F.env").status_code == 404
    assert c.get("/laporan/secret.html").status_code == 404


def test_security_headers(world):
    _, _, c, _ = world
    r = c.get("/login")
    assert r.headers["X-Frame-Options"] == "DENY" and "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert 'name="robots" content="noindex' in r.text
    cookie = r.headers.get("set-cookie", "")
    assert "httponly" in cookie.lower() and "samesite=lax" in cookie.lower()


def test_telegram_webhook_secret(world):
    svc, run, c, fake = world
    rec_id = run.tickers[0].stored_id
    update = {"update_id": 9, "callback_query": {"id": "cb", "data": f"ap:{rec_id}", "from": {"id": int(OWNER)},
                                                 "message": {"message_id": 1, "chat": {"id": int(OWNER)}}}}
    assert c.post("/telegram/webhook", json=update).status_code == 403
    assert c.post("/telegram/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "salah"}).status_code == 403
    assert repo.get_recommendation(svc.engine, rec_id)["status"] == "PENDING"
    r = c.post("/telegram/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "s" * 32})
    assert r.status_code == 200 and r.json()["result"] == "approved"
    assert repo.get_recommendation(svc.engine, rec_id)["status"] == "APPROVED"


def test_webhook_disabled_without_secret(make_svc_factory, dash_env):
    svc = make_svc_factory(NOW)
    c = TestClient(create_app(svc.cfg, svc.engine, https_only=False, telegram_env=tg.TelegramEnv("T", OWNER, "")))
    assert c.post("/telegram/webhook", json={}).status_code == 404


def test_hasil_page(world):
    svc, run, c, _ = world
    assert c.get("/hasil", follow_redirects=False).status_code == 303
    login(c)
    r = c.get("/hasil")
    assert r.status_code == 200 and "Paper trading" in r.text and "Backtest terakhir" in r.text


def test_times_rendered_as_local_time_elements(world):
    """Waktu dikirim sebagai <time datetime=UTC> (diubah ke zona browser oleh JS), teks cadangan WIB."""
    import re as _re
    _, _, c, _ = world
    login(c)
    html = c.get("/").text
    m = _re.search(r'<time class="lt" datetime="(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)">([^<]+ WIB)</time>', html)
    assert m, "elemen <time> tidak ditemukan"
    assert 'src="/static/js/local-time.js"' in html and 'id="tz-mode"' in html
    js = c.get("/static/js/local-time.js")
    assert js.status_code == 200 and "resolvedOptions().timeZone" in js.text


# --- tombol Refresh rekomendasi ------------------------------------------------------------------
def test_refresh_button_runs_pipeline_in_background(make_svc_factory, dash_env):
    from tests.test_pipeline import frames
    from aldef.pipeline import refresh as rf
    svc = make_svc_factory(NOW, frames=frames())
    launched = []
    app = create_app(svc.cfg, svc.engine, https_only=False, services=svc, refresh_launcher=launched.append)
    c = TestClient(app)
    login(c)
    page_ = c.get("/recs").text
    assert "Perbarui rekomendasi" in page_ and 'action="/recs/refresh"' in page_
    assert 'src="/static/js/recs.js"' in page_
    tok = csrf_of(page_)
    assert c.post("/recs/refresh", data={"market": "NASDAQ", "csrf": "palsu"}).status_code == 403
    assert c.post("/recs/refresh", data={"market": "XYZ", "csrf": tok}).status_code == 400
    r = c.post("/recs/refresh", data={"market": "NASDAQ", "csrf": tok}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/recs?jobs=")
    assert len(launched) == 1
    job_id = launched[0]
    # klik kedua saat masih berjalan → tidak membuat job baru
    c.post("/recs/refresh", data={"market": "NASDAQ", "csrf": tok}, follow_redirects=False)
    assert launched == [job_id, job_id]
    st = c.get(f"/api/jobs?ids={job_id}").json()["jobs"][0]
    assert st["status"] == "running" and st["market"] == "NASDAQ"
    # proses latar belakang (di sini dijalankan langsung): watchlist fake → selesai
    res = rf.execute(svc, job_id)
    assert res["status"] == "ok"
    st = c.get(f"/api/jobs?ids={job_id}").json()["jobs"][0]
    assert st["status"] == "ok" and st["run_id"]
    assert "NASDAQ: " in c.get("/recs").text


def test_refresh_all_and_api_requires_login(make_svc_factory, dash_env):
    svc = make_svc_factory(NOW)
    launched = []
    c = TestClient(create_app(svc.cfg, svc.engine, https_only=False, services=svc, refresh_launcher=launched.append))
    assert c.get("/api/jobs?ids=1").status_code == 401
    login(c)
    c.post("/recs/refresh", data={"market": "ALL", "csrf": csrf_of(c.get("/recs").text)})
    assert len(launched) == 3
    assert c.get("/api/jobs?ids=abc").status_code == 400


def test_mobile_markup(world):
    """Ponsel: menu ringkas, kartu rekomendasi, tabel bertumpuk via ui.js."""
    _, run, c, _ = world
    login(c)
    html = c.get("/recs").text
    assert 'class="mnav"' in html and "☰ Menu" in html and 'src="/static/js/ui.js"' in html
    assert 'class="mlist"' in html and 'class="mcard"' in html and 'class="stack mhide"' in html
    assert 'class="grid kpis"' in c.get("/").text
    assert c.get("/static/js/ui.js").status_code == 200


def test_macro_card_on_overview(world):
    """Kartu Makroekonomi membaca aturan macro_* dari regime terakhir (tanpa fetch baru)."""
    from aldef.core import schema
    svc, _, c, _ = world
    assert "Belum ada data makro" in (login(c) and c.get("/")).text  # run fixture tanpa data makro
    rules = [
        {"rule": "macro_fed_not_hiking", "passed": True, "value": 24.0, "op": "<=", "threshold": 50.0, "message": "x"},
        {"rule": "macro_cpi_yoy_max", "passed": False, "value": 4.08, "op": "<=", "threshold": 3.5, "message": "x"},
        {"rule": "macro_no_sahm_recession", "passed": False, "value": None, "op": "<", "threshold": 0.5,
         "message": "data pengangguran kosong [data missing/stale]"},
        {"rule": "index_above_ma200", "passed": True, "value": 1.0, "op": ">", "threshold": 0.0, "message": "x"},
    ]
    later = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
    with svc.engine.begin() as conn:
        conn.execute(schema.market_regimes.insert().values(
            run_id=None, market="NASDAQ", as_of=later, regime="NEUTRAL", score=50.0, rules=rules, sources=[],
            created_at=later))
    home = c.get("/").text
    assert "<h2>Makroekonomi</h2>" in home
    assert "The Fed tidak menaikkan suku bunga" in home and "Inflasi AS terkendali" in home
    assert "belum ada data" in home and "[data missing/stale]" not in home
    assert "index_above_ma200" not in home.split("<h2>Makroekonomi</h2>")[1].split("<h2>")[0]


def test_bearish_section_on_overview(world):
    from aldef.core import schema
    svc, _, c, _ = world
    login(c)
    assert "Tidak ada saham watchlist/portofolio berstatus WASPADA atau BEARISH" in c.get("/").text
    rules = [{"rule": "bear_death_cross", "passed": True, "value": 1.0, "op": "<", "threshold": 2.0, "message": "x"},
             {"rule": "bear_rsi_weak", "passed": False, "value": 55.0, "op": "<", "threshold": 40.0, "message": "x"}]
    with svc.engine.begin() as conn:
        for t, lvl in (("DOWNCO", "BEARISH"), ("SAFECO", "AMAN")):
            conn.execute(schema.bearish_alerts.insert().values(
                run_id=None, market="NASDAQ", ticker=t, level=lvl, score=71.4, as_of=NOW, rules=rules, values={},
                created_at=datetime.now(UTC)))
    html = c.get("/").text
    section = html.split("<h2>Peringatan bearish</h2>")[1].split("<h2>")[0]
    assert "DOWNCO" in section and "BEARISH" in section and "death_cross" in section
    assert "SAFECO" not in section


def test_premium_login_page(world):
    _, _, c, _ = world
    html = c.get("/login").text
    assert 'id="toggle-password"' in html and 'aria-controls="password"' in html and 'type="button"' in html
    assert '<script src="/static/js/login.js" defer></script>' in html
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None      # CSP: tanpa script inline
    assert 'type="password"' in html and 'autocomplete="current-password"' in html
    assert 'href="/recs"' not in html                                   # menu dashboard tidak tampil sebelum login
    js = c.get("/static/js/login.js")
    assert js.status_code == 200 and "Sembunyikan password" in js.text


def test_login_error_keeps_username_escaped(world):
    _, _, c, _ = world
    tok = csrf_of(c.get("/login").text)
    r = c.post("/login", data={"username": '"><b>x', "password": "salah", "csrf": tok})
    assert "Username atau password salah." in r.text and 'role="alert"' in r.text
    assert 'value="&#34;&gt;&lt;b&gt;x"' in r.text and "<b>x" not in r.text


def test_outdated_schema_shows_upgrade_page(make_svc_factory, dash_env):
    import sqlalchemy as sa

    from aldef.core.db import head_revision
    svc = make_svc_factory(NOW)
    with svc.engine.begin() as conn:
        conn.execute(sa.text("UPDATE alembic_version SET version_num = '0005'"))
    c = TestClient(create_app(svc.cfg, svc.engine, https_only=False))
    r = c.get("/login")
    assert r.status_code == 503 and "Database perlu di-upgrade" in r.text and "aldef db upgrade" in r.text
    assert f"<code>{head_revision()}</code>" in r.text and "<code>0005</code>" in r.text
    h = c.get("/healthz")
    assert h.status_code == 503 and h.json()["schema"] == "0005"


def test_unexpected_error_is_logged_with_reference(world, monkeypatch):
    svc, _, c, _ = world
    login(c)

    def boom(*a, **k):
        raise RuntimeError("tabel hilang")

    monkeypatch.setattr(repo, "latest_bearish", boom)
    app = c.app
    r = TestClient(app, raise_server_exceptions=False, cookies=c.cookies).get("/")
    assert r.status_code == 500 and "Terjadi kesalahan di server" in r.text
    ref = re.search(r"ref=([0-9a-f]{8})", r.text).group(1)
    log = (svc.cfg.logs_dir / "web-error.log").read_text(encoding="utf-8")
    assert f"ref={ref} GET /" in log and "RuntimeError: tabel hilang" in log
