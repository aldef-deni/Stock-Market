"""Dashboard web (FastAPI): rekomendasi, keputusan, run/job, laporan, regime pasar + webhook Telegram.

Keamanan:
- Semua halaman wajib login (DASHBOARD_USER / DASHBOARD_PASSWORD dari .env). Jika kredensial atau
  DASHBOARD_SECRET_KEY kosong/lemah → dashboard menolak semua akses (fail closed).
- Login dikunci per IP setelah N kali gagal. Cookie sesi ditandatangani, HttpOnly, SameSite=Lax.
- Semua POST (keputusan, logout) memakai token CSRF.
- Webhook Telegram diverifikasi dengan header X-Telegram-Bot-Api-Secret-Token.
- Tidak ada eksekusi order: Approve/Reject hanya mengubah status di database.

Jalankan lokal:  uvicorn aldef.web.app:app --reload
cPanel/Passenger: passenger_wsgi.py (lihat root project).

Catatan cPanel: bila folder aplikasi = document root, server web bisa menyajikan file fisik langsung
(tanpa login). Karena itu laporan disajikan lewat /laporan/... (bukan /reports/... yang sama dengan
nama folder), dan .htaccess wajib memblokir akses langsung ke file — lihat deploy/htaccess-aldef.conf.
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
import time
from datetime import timedelta
from pathlib import Path

import sqlalchemy as sa
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from aldef import __version__
from aldef.core import repo, schema
from aldef.core.config import AppConfig, load_config
from aldef.core.timeutil import fmt_display, utcnow
from aldef.reporting.render import DISCLAIMER, money, num

TEMPLATES = Path(__file__).parent / "templates"
REPORT_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}_(IDX|NASDAQ|NYSE|ALL)_[a-z]+\.html$")
STATUSES = ("PENDING", "APPROVED", "REJECTED", "BLOCKED")
MARKETS = ("IDX", "NASDAQ", "NYSE")


class DashboardAuth:
    def __init__(self, user: str, password: str, secret: str, max_attempts: int, lock_minutes: float):
        self.user, self.password, self.secret = user, password, secret
        self.max_attempts, self.lock_seconds = max_attempts, lock_minutes * 60
        self._fails: dict[str, tuple[int, float]] = {}

    @classmethod
    def from_env(cls, cfg: AppConfig) -> "DashboardAuth":
        d = cfg.settings.dashboard
        return cls(os.environ.get("DASHBOARD_USER", "").strip(), os.environ.get("DASHBOARD_PASSWORD", ""),
                   os.environ.get("DASHBOARD_SECRET_KEY", ""), d.login_max_attempts, d.login_lock_minutes)

    @property
    def problem(self) -> str | None:
        if not self.user or not self.password:
            return "DASHBOARD_USER / DASHBOARD_PASSWORD belum di-set di .env"
        if len(self.password) < 10:
            return "DASHBOARD_PASSWORD terlalu pendek (minimal 10 karakter)"
        if len(self.secret) < 32:
            return "DASHBOARD_SECRET_KEY kosong/terlalu pendek (minimal 32 karakter acak)"
        return None

    def locked(self, ip: str) -> bool:
        n, since = self._fails.get(ip, (0, 0.0))
        if n >= self.max_attempts and time.monotonic() - since < self.lock_seconds:
            return True
        if n >= self.max_attempts:
            self._fails.pop(ip, None)
        return False

    def check(self, ip: str, user: str, password: str) -> bool:
        ok = hmac.compare_digest(user.encode(), self.user.encode()) & \
            hmac.compare_digest(password.encode(), self.password.encode())
        if ok:
            self._fails.pop(ip, None)
            return True
        n, since = self._fails.get(ip, (0, time.monotonic()))
        self._fails[ip] = (n + 1, since if n else time.monotonic())
        return False


def escape_html(v) -> str:
    from markupsafe import escape

    return str(escape(v))


_PAGE_STYLE = ("body{margin:0;font:15px/1.6 system-ui,-apple-system,'Segoe UI',sans-serif;background:#0b0d14;color:#e8ebf2;"
               "display:grid;place-items:center;min-height:100vh;padding:16px;box-sizing:border-box}"
               ".c{max-width:560px;background:#131722;border:1px solid #262c3b;border-radius:16px;padding:28px}"
               "h1{font-size:1.3rem;margin:0 0 .6rem}code,pre{background:#0f131c;border:1px solid #262c3b;border-radius:8px;"
               "padding:.1rem .35rem;font-size:.88rem}pre{padding:.7rem .9rem;overflow-x:auto}p{color:#c3c8dc}"
               "a{color:#9b7bff}")
SCHEMA_PAGE = ("<!doctype html><html lang=id><head><meta charset=utf-8><meta name=viewport content='width=device-width,"
               "initial-scale=1'><meta name=robots content='noindex'><title>Perlu upgrade database — Aldef</title>"
               "<style>" + _PAGE_STYLE.replace("{", "{{").replace("}", "}}") + "</style></head><body><div class=c>"
               "<h1>Database perlu di-upgrade</h1>"
               "<p>Versi aplikasi ini membutuhkan skema database revisi <code>{head}</code>, "
               "sedangkan database masih di revisi <code>{current}</code>.</p>"
               "<p>Jalankan di Terminal cPanel (virtualenv aplikasi aktif, di folder aplikasi):</p>"
               "<pre>pip install -e .\naldef db upgrade</pre>"
               "<p>Lalu klik <b>STOP APP</b> dan <b>START APP</b> di Setup Python App. "
               "Halaman ini juga hilang sendiri ±1 menit setelah upgrade berhasil.</p></div></body></html>")
ERROR_PAGE = ("<!doctype html><html lang=id><head><meta charset=utf-8><meta name=viewport content='width=device-width,"
              "initial-scale=1'><meta name=robots content='noindex'><title>Terjadi kesalahan — Aldef</title>"
              "<style>" + _PAGE_STYLE.replace("{", "{{").replace("}", "}}") + "</style></head><body><div class=c>"
              "<h1>Terjadi kesalahan di server</h1>"
              "<p>Permintaan tidak bisa diproses. Detail lengkap tercatat di <code>logs/web-error.log</code> "
              "dengan kode referensi <code>{ref}</code>.</p>"
              "<p>Di Terminal cPanel: <code>grep -A 40 'ref={ref}' logs/web-error.log</code></p>"
              "<p><a href='/'>Kembali ke dashboard</a></p></div></body></html>")


def create_app(cfg: AppConfig | None = None, engine=None, *, https_only: bool | None = None,
               telegram_client=None, telegram_env=None, services=None,
               refresh_launcher=None) -> FastAPI:
    cfg = cfg or load_config()
    if engine is None:
        from aldef.pipeline.factory import build_engine

        engine = build_engine(cfg)
    _svc_cache: dict = {}

    def svc():
        """Services (provider data, event log) untuk halaman saham — dibuat sekali per proses."""
        if services is not None:
            return services
        if "svc" not in _svc_cache:
            from aldef.core.events import EventLogger
            from aldef.core.marketdata import MarketData
            from aldef.pipeline.runner import Services

            events = EventLogger(cfg.logs_dir, engine)
            _svc_cache["svc"] = Services(cfg=cfg, md=MarketData.from_config(cfg, engine=engine, events=events),
                                         events=events, engine=engine)
        return _svc_cache["svc"]
    auth = DashboardAuth.from_env(cfg)
    tz = cfg.settings.app.display_timezone
    if https_only is None:
        https_only = (cfg.settings.app.public_base_url or "").startswith("https://")

    app = FastAPI(title="Aldef Market Reader", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=auth.secret or secrets.token_urlsafe(32),
                       session_cookie="aldef_session", max_age=int(cfg.settings.dashboard.session_hours * 3600),
                       same_site="lax", https_only=https_only)

    from fastapi.staticfiles import StaticFiles

    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    templates = Jinja2Templates(directory=str(TEMPLATES))
    # Semua template dashboard adalah HTML (*.html.j2). Default Jinja hanya meng-escape ekstensi .html/.xml,
    # jadi *.j2 TIDAK ter-escape — aktifkan selalu agar data eksternal (judul berita, nama emiten) aman.
    templates.env.autoescape = True

    def pct(v, d=2):
        return "-" if v is None else f"{v:+.{d}f}%"

    def pctu(v, d=1):
        return "-" if v is None else f"{v:.{d}f}%"

    def compact(v):
        if v is None:
            return "-"
        for div, suf in ((1e12, "T"), (1e9, "M"), (1e6, "jt"), (1e3, "rb")):
            if abs(v) >= div:
                return f"{v / div:,.2f} {suf}"
        return f"{v:,.0f}"

    def smart(v):
        """Angka aturan: ringkas bila besar (nilai transaksi), 2 desimal bila kecil."""
        if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) >= 1e6:
            return compact(v)
        return num(v, 2)

    def local_time(dt):
        """<time datetime=UTC> berisi teks WIB (cadangan). static/js/local-time.js mengubahnya ke zona
        waktu browser pengguna. Penyimpanan tetap UTC; laporan file (.md/.html) tetap WIB."""
        from markupsafe import Markup, escape

        from aldef.core.timeutil import iso_utc

        if dt is None:
            return "-"
        return Markup(f'<time class="lt" datetime="{escape(iso_utc(dt))}">{escape(fmt_display(dt, tz))}</time>')

    def wib_iso(v):
        from aldef.core.timeutil import parse_iso_utc

        return local_time(parse_iso_utc(v)) if v else "-"

    templates.env.filters.update(money=money, num=num, wib=local_time, pct=pct, pctu=pctu, compact=compact,
                                 smart=smart, wib_iso=wib_iso)
    templates.env.globals.update(disclaimer=DISCLAIMER, version=__version__, markets=MARKETS, statuses=STATUSES)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp: Response = await call_next(request)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                   "img-src 'self' data:; frame-ancestors 'none'")
        if https_only:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        return resp

    # --- skema database & error 500 -----------------------------------------------------------
    # Migrasi tertinggal (mis. lupa `aldef db upgrade` setelah deploy) → halaman 503 yang jelas,
    # bukan "Internal Error". Dicek ulang tiap 60 detik sehingga pulih sendiri setelah upgrade.
    from aldef.core.db import current_revision, head_revision

    _schema = {"at": 0.0, "current": None, "head": None, "error": None}

    def schema_state() -> dict:
        now = time.monotonic()
        if now - _schema["at"] > 60 or _schema["at"] == 0.0:
            try:
                _schema["head"] = _schema["head"] or head_revision()
                _schema["current"] = current_revision(engine)
                _schema["error"] = None
            except Exception as exc:  # DB mati → biarkan route yang menangani (healthz: degraded)
                _schema["error"] = f"{exc.__class__.__name__}"
            _schema["at"] = now
        return _schema

    SKIP_SCHEMA = ("/healthz", "/static/", "/favicon.svg", "/telegram/")

    @app.middleware("http")
    async def schema_guard(request: Request, call_next):
        path = request.url.path
        if not path.startswith(SKIP_SCHEMA):
            st = schema_state()
            if st["error"] is None and st["current"] != st["head"]:
                return HTMLResponse(SCHEMA_PAGE.format(current=escape_html(st["current"] or "kosong"),
                                                       head=escape_html(st["head"] or "?")), status_code=503)
        return await call_next(request)

    error_log = cfg.logs_dir / "web-error.log"

    @app.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception):
        """Error tak terduga → catat traceback ke logs/web-error.log + halaman dengan kode referensi."""
        import traceback

        ref = secrets.token_hex(4)
        try:
            error_log.parent.mkdir(parents=True, exist_ok=True)
            if error_log.exists() and error_log.stat().st_size > 2_000_000:   # rotasi sederhana ±2 MB
                error_log.replace(error_log.with_suffix(".log.1"))
            with error_log.open("a", encoding="utf-8") as f:
                f.write(f"=== {utcnow().isoformat()} ref={ref} {request.method} {request.url.path}\n")
                f.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) + "\n")
        except Exception:
            pass
        return HTMLResponse(ERROR_PAGE.format(ref=ref), status_code=500)

    # --- helpers --------------------------------------------------------------------------
    def ip_of(request: Request) -> str:
        return request.client.host if request.client else "?"

    def csrf_token(request: Request) -> str:
        tok = request.session.get("csrf")
        if not tok:
            tok = secrets.token_urlsafe(24)
            request.session["csrf"] = tok
        return tok

    def check_csrf(request: Request, token: str) -> None:
        if not token or not hmac.compare_digest(token, request.session.get("csrf", "")):
            raise HTTPException(403, "Token CSRF tidak valid — muat ulang halaman")

    def page(request: Request, template: str, /, **ctx) -> HTMLResponse:
        return templates.TemplateResponse(request, template, {"user": request.session.get("user"),
                                                          "csrf": csrf_token(request), **ctx})

    def require_login(request: Request):
        if auth.problem:
            raise HTTPException(503, f"Dashboard belum dikonfigurasi: {auth.problem}")
        if request.session.get("user") != auth.user:
            raise _Redirect("/login")

    class _Redirect(Exception):
        def __init__(self, url):
            self.url = url

    @app.exception_handler(_Redirect)
    async def _redir(request: Request, exc: _Redirect):
        return RedirectResponse(exc.url, status_code=303)

    # --- publik -----------------------------------------------------------------------------
    FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" '
               'fill="#1f5fbf"/><path d="M6 22l6-7 5 4 9-11" fill="none" stroke="#fff" stroke-width="3" '
               'stroke-linecap="round" stroke-linejoin="round"/></svg>')

    @app.get("/favicon.ico")
    @app.get("/favicon.svg")
    def favicon():
        return Response(FAVICON, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/healthz")
    def healthz():
        try:
            with engine.connect() as conn:
                conn.execute(sa.text("SELECT 1"))
            db = True
        except Exception:
            db = False
        st = schema_state() if db else {"current": None, "head": None}
        schema_ok = db and st["current"] == st["head"]
        return JSONResponse({"status": "ok" if schema_ok else "degraded", "db": db, "version": __version__,
                             "schema": st["current"], "schema_head": st["head"]},
                            status_code=200 if schema_ok else 503)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        if auth.problem:
            return HTMLResponse(f"<h1>503</h1><p>Dashboard belum dikonfigurasi: {auth.problem}</p>", 503)
        return page(request, "login.html.j2", error=None)

    @app.post("/login")
    def login(request: Request, username: str = Form(""), password: str = Form(""), csrf: str = Form("")):
        if auth.problem:
            raise HTTPException(503, auth.problem)
        check_csrf(request, csrf)
        ip = ip_of(request)
        if auth.locked(ip):
            return page(request, "login.html.j2", error="Terlalu banyak percobaan. Coba lagi nanti.",
                        username=username[:64])
        if not auth.check(ip, username, password):
            return page(request, "login.html.j2", error="Username atau password salah.", username=username[:64])
        request.session.clear()
        request.session["user"] = auth.user
        request.session["csrf"] = secrets.token_urlsafe(24)
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form("")):
        check_csrf(request, csrf)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # --- halaman (wajib login) --------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request):
        require_login(request)
        t = schema.recommendations
        with engine.connect() as conn:
            counts = dict(conn.execute(sa.select(t.c.status, sa.func.count()).group_by(t.c.status)).all())
            j = schema.scheduled_jobs
            jobs = [dict(r._mapping) for r in conn.execute(sa.select(j).order_by(j.c.started_at.desc()).limit(8))]
        from aldef.pipeline.scheduler import upcoming

        bearish = repo.latest_bearish(engine, since=utcnow() - timedelta(days=7))
        return page(request, "overview.html.j2", regimes=repo.latest_regimes(engine), counts=counts, bearish=bearish,
                    pending=repo.list_recommendations(engine, status="PENDING", limit=20), jobs=jobs,
                    upcoming=upcoming(cfg, n=1)[:6])

    @app.get("/recs", response_class=HTMLResponse)
    def recs(request: Request, status: str | None = None, market: str | None = None):
        require_login(request)
        status = status if status in STATUSES else None
        market = market if market in MARKETS else None
        rows = repo.list_recommendations(engine, status=status, market=market, limit=200)
        from aldef.pipeline import refresh

        now = utcnow()
        active = refresh.active_jobs(engine, now)
        return page(request, "recs.html.j2", rows=rows, status=status, market=market, active_jobs=active,
                    active_ids=",".join(str(j["id"]) for j in active), last_runs=refresh.last_runs(engine),
                    message=request.query_params.get("msg"))

    @app.post("/recs/refresh")
    def recs_refresh(request: Request, market: str = Form(...), csrf: str = Form("")):
        """Tombol Refresh: jalankan pipeline watchlist sekarang (proses latar belakang)."""
        require_login(request)
        check_csrf(request, csrf)
        from aldef.pipeline import refresh

        markets = list(MARKETS) if market == "ALL" else [market] if market in MARKETS else []
        if not markets:
            raise HTTPException(400, "pasar tidak valid")
        ids = refresh.request(engine, markets, utcnow())
        launch = refresh_launcher or (lambda job_id: refresh.spawn(job_id, cfg.root))
        for job_id in ids:
            launch(job_id)
        return RedirectResponse(f"/recs?jobs={','.join(map(str, ids))}", status_code=303)

    @app.get("/api/jobs")
    def api_jobs(request: Request, ids: str = ""):
        if auth.problem or request.session.get("user") != auth.user:
            return JSONResponse({"detail": "login diperlukan"}, status_code=401)
        from aldef.pipeline import refresh

        try:
            id_list = [int(x) for x in ids.split(",") if x.strip()][:10]
        except ValueError:
            raise HTTPException(400, "ids tidak valid")
        return JSONResponse({"jobs": refresh.status(engine, id_list)}, headers={"Cache-Control": "no-store"})

    @app.get("/recs/{rec_id}", response_class=HTMLResponse)
    def rec_detail(request: Request, rec_id: str):
        require_login(request)
        row = repo.get_recommendation(engine, rec_id)
        if row is None:
            raise HTTPException(404, "Rekomendasi tidak ditemukan")
        d = schema.decisions
        with engine.connect() as conn:
            decision = conn.execute(sa.select(d).where(d.c.recommendation_id == rec_id)).first()
        return page(request, "rec_detail.html.j2", r=row, decision=dict(decision._mapping) if decision else None,
                    risk_failed=[x for x in row["risk_reasons"] if not x["passed"]],
                    risk_passed=[x for x in row["risk_reasons"] if x["passed"]],
                    links=[s for s in row["sources"] if s.get("url")], message=request.query_params.get("msg"))

    @app.post("/recs/{rec_id}/decide")
    def decide(request: Request, rec_id: str, decision: str = Form(...), note: str = Form(""),
               csrf: str = Form("")):
        require_login(request)
        check_csrf(request, csrf)
        mapping = {"approve": "APPROVED", "reject": "REJECTED"}
        if decision not in mapping:
            raise HTTPException(400, "keputusan tidak valid")
        try:
            repo.decide(engine, rec_id, mapping[decision], channel="dashboard", decided_at=utcnow(),
                        actor=f"dashboard:{auth.user}", note=note.strip()[:500] or None)
            msg = f"Keputusan tersimpan: {mapping[decision]}"
        except repo.DecisionError as exc:
            msg = str(exc)
        from urllib.parse import quote

        return RedirectResponse(f"/recs/{rec_id}?msg={quote(msg)}", status_code=303)

    @app.get("/decisions", response_class=HTMLResponse)
    def decisions(request: Request):
        require_login(request)
        d, r = schema.decisions, schema.recommendations
        stmt = (sa.select(d, r.c.ticker, r.c.market, r.c.action, r.c.setup, r.c.entry, r.c.currency)
                .join(r, r.c.id == d.c.recommendation_id).order_by(d.c.decided_at.desc()).limit(200))
        return page(request, "decisions.html.j2", rows=repo.fetch_all(engine, stmt))

    # --- detail saham ----------------------------------------------------------------------
    from aldef.web import stock

    def _resolve_or_404(ticker: str):
        try:
            return stock.resolve(svc(), ticker)
        except stock.TickerNotFound:
            raise HTTPException(404, f"Ticker {ticker} tidak ditemukan")

    @app.get("/cari", response_class=HTMLResponse)
    def cari(request: Request, q: str = ""):
        require_login(request)
        q = q.strip()[:20]
        if not q:
            return page(request, "cari.html.j2", q="", suggestions=[])
        try:
            r = stock.resolve(svc(), q)
        except stock.TickerNotFound as exc:
            return page(request, "cari.html.j2", q=q, suggestions=exc.suggestions)
        return RedirectResponse(f"/saham/{r.ticker}", status_code=303)

    @app.get("/saham/{ticker}", response_class=HTMLResponse)
    def saham(request: Request, ticker: str):
        require_login(request)
        r = _resolve_or_404(ticker.upper())
        if r.ticker != ticker:
            return RedirectResponse(f"/saham/{r.ticker}", status_code=303)
        ctx = stock.page_context(svc(), r.ticker, r.market)
        analisa = request.session.pop("analisa", None)  # tampil sekali setelah tombol Analisa diklik
        if analisa and analisa.get("ticker") != r.ticker:
            analisa = None
        return page(request, "saham.html.j2", **ctx, analisa=analisa, message=request.query_params.get("msg"))

    @app.get("/api/saham/{ticker}/chart")
    def saham_chart(request: Request, ticker: str):
        if auth.problem or request.session.get("user") != auth.user:
            return JSONResponse({"detail": "login diperlukan"}, status_code=401)
        r = _resolve_or_404(ticker.upper())
        return JSONResponse(stock.chart_payload(svc(), r.ticker, r.market),
                            headers={"Cache-Control": "private, max-age=300"})

    @app.get("/saham/{ticker}/opsi", response_class=HTMLResponse)
    def saham_opsi(request: Request, ticker: str):
        require_login(request)
        r = _resolve_or_404(ticker.upper())
        if r.ticker != ticker:
            return RedirectResponse(f"/saham/{r.ticker}/opsi", status_code=303)
        return page(request, "opsi.html.j2", **stock.options_context(svc(), r.ticker, r.market))

    @app.post("/saham/{ticker}/analisa")
    def saham_analisa(request: Request, ticker: str, csrf: str = Form("")):
        require_login(request)
        check_csrf(request, csrf)
        r = _resolve_or_404(ticker.upper())
        from urllib.parse import quote

        from aldef.pipeline.runner import analyze_single

        try:
            run = analyze_single(svc(), r.ticker, r.market)
        except Exception as exc:
            return RedirectResponse(f"/saham/{r.ticker}?msg={quote('Analisa gagal: ' + exc.__class__.__name__)}",
                                    status_code=303)
        request.session["analisa"] = stock.analysis_summary(run, cfg)
        return RedirectResponse(f"/saham/{r.ticker}#hasil-analisa", status_code=303)

    @app.get("/hasil", response_class=HTMLResponse)
    def hasil(request: Request):
        require_login(request)
        from aldef.evaluation import report as perf_report

        # Tanpa akses provider (cepat): benchmark paper ada di laporan kinerja; backtest dari database.
        ctx = perf_report.build(engine, cfg, md=None)
        return page(request, "hasil.html.j2", **ctx)

    @app.get("/runs", response_class=HTMLResponse)
    def runs(request: Request):
        require_login(request)
        r, j = schema.runs, schema.scheduled_jobs
        return page(request, "runs.html.j2",
                    runs=repo.fetch_all(engine, sa.select(r).order_by(r.c.started_at.desc()).limit(100)),
                    jobs=repo.fetch_all(engine, sa.select(j).order_by(j.c.started_at.desc()).limit(100)))

    @app.get("/laporan", response_class=HTMLResponse)
    def reports(request: Request):
        require_login(request)
        files = sorted((p for p in cfg.reports_dir.glob("*.html") if REPORT_NAME.match(p.name)),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:200]
        return page(request, "reports.html.j2", files=files)

    @app.get("/laporan/{name}")
    def report_file(request: Request, name: str):
        require_login(request)
        if not REPORT_NAME.match(name):  # cegah path traversal
            raise HTTPException(404)
        path = cfg.reports_dir / name
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="text/html; charset=utf-8")

    # --- webhook Telegram ---------------------------------------------------------------------
    @app.post("/telegram/webhook")
    async def telegram_webhook(request: Request):
        from aldef.core.events import EventLogger
        from aldef.notify.telegram import BotContext, TelegramClient, TelegramEnv, handle_update

        env = telegram_env or TelegramEnv.load()
        if not env.configured or len(env.webhook_secret) < 16:
            raise HTTPException(404)
        given = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(given, env.webhook_secret):
            raise HTTPException(403)
        update = await request.json()
        events = EventLogger(cfg.logs_dir, engine)
        client = telegram_client or TelegramClient(env.token)
        try:
            result = handle_update(update, BotContext(cfg=cfg, engine=engine, client=client,
                                                      owner_chat_id=env.owner_chat_id, events=events))
        except Exception as exc:  # balas 200 agar Telegram tidak mengulang terus; error dicatat
            events.log("telegram_webhook_error", "ERROR", error=repr(exc))
            result = "error"
        return {"ok": True, "result": result}

    return app


def _lazy_app():  # pragma: no cover - dipakai uvicorn "aldef.web.app:app"
    return create_app()


def __getattr__(name):  # pragma: no cover
    if name == "app":
        return _lazy_app()
    raise AttributeError(name)
