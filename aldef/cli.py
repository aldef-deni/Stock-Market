"""CLI `aldef` — rule-based, tanpa AI, tanpa eksekusi order. Alat bantu riset, bukan saran keuangan."""

from __future__ import annotations

import json
import sys
from datetime import timedelta

import typer

from aldef.core.calendars import for_market
from aldef.core.config import MARKETS, load_config, market_for_ticker
from aldef.core.timeutil import fmt_display, utcnow

app = typer.Typer(help="Aldef Market Reader - rule-based, tanpa AI. Alat bantu riset, bukan saran keuangan.",
                  no_args_is_help=True, pretty_exceptions_enable=False)
db_app = typer.Typer(help="Database (MySQL) & migrasi")
symbols_app = typer.Typer(help="Daftar simbol/emiten")
scheduler_app = typer.Typer(help="Scheduler per pasar berbasis kalender bursa")
telegram_app = typer.Typer(help="Bot Telegram (notifikasi & Approve/Reject)")
paper_app = typer.Typer(help="Paper trading rekomendasi APPROVED (Fase 3)")
app.add_typer(db_app, name="db")
app.add_typer(symbols_app, name="symbols")
app.add_typer(scheduler_app, name="scheduler")
app.add_typer(telegram_app, name="telegram")
app.add_typer(paper_app, name="paper")

# Konsol Windows sering bukan UTF-8; paksa agar karakter seperti '—' tidak rusak/crash.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8")
    except Exception:
        pass


@app.callback()
def _main(verbose: bool = typer.Option(False, "--verbose", "-v", help="Tampilkan log event di konsol")):
    """Semua event tetap dicatat lengkap di logs/*.jsonl dan tabel events."""
    import logging

    logging.basicConfig(level=logging.INFO if verbose else logging.ERROR,
                        format="%(levelname)s %(name)s: %(message)s")
    if not verbose:
        for name in ("yfinance", "peewee", "urllib3"):
            logging.getLogger(name).setLevel(logging.CRITICAL)


def _market_opt(m: str) -> str:
    m = m.upper()
    if m not in MARKETS:
        raise typer.BadParameter(f"market harus salah satu dari {MARKETS}")
    return m


def _services(cfg, no_db: bool):
    from aldef.pipeline.factory import SchemaOutdated, build_services

    try:
        return build_services(cfg, use_db=not no_db)
    except (RuntimeError, SchemaOutdated) as exc:
        typer.secho(f"Database: {exc}\nGunakan --no-db untuk menjalankan tanpa menyimpan ke database.",
                    fg="red", err=True)
        raise typer.Exit(2)


def _print_run(run, cfg):
    tz = cfg.settings.app.display_timezone
    typer.echo(f"Run {run.run_id}  ({fmt_display(run.started_at, tz)})")
    if run.regime:
        typer.echo(f"Regime {run.market}: {run.regime.regime.value} (skor {run.regime.score}) - {run.regime.reason}")
    if run.usdidr is not None:
        typer.echo(f"USD/IDR: {run.usdidr.value} [{run.usdidr.freshness.value}]")
    for t in run.tickers:
        r = t.recommendation
        if t.error:
            typer.secho(f"  {t.ticker:9} ERROR {t.error}", fg="red")
        elif r is not None:
            failed = [x.rule for x in r.risk_reasons if not x.passed]
            color = "green" if r.status.value == "PENDING" else "yellow"
            typer.secho(f"  {t.ticker:9} {r.action.value:5} {r.setup or '-':16} total={r.scores.total:5.1f} "
                        f"risk={r.risk_verdict.value:5} status={r.status.value:8} id={t.stored_id or r.id}"
                        + (f"  blokir: {', '.join(failed)}" if failed else ""), fg=color)
        elif t.exit is not None:
            typer.echo(f"  {t.ticker:9} {t.exit.action.value} (posisi dimiliki)")
        elif t.best is not None:
            typer.echo(f"  {t.ticker:9} -     {t.best.setup:16} trading={t.best.score:5.1f} "
                       f"gagal: {', '.join(r.rule for r in t.best.rules_failed)}")
    for p in run.report_paths:
        typer.echo(f"Laporan: {p}")
    warn = [t.bearish for t in run.tickers if getattr(t, "bearish", None) is not None and t.bearish.is_warning]
    if warn:
        typer.secho("Peringatan bearish: " + ", ".join(f"{b.ticker} {b.level}" for b in warn), fg="yellow")
    if run.errors:
        typer.secho(f"{len(run.errors)} error — lihat logs/", fg="red")


@app.command("run")
def run_cmd(market: str = typer.Option(..., "--market", "-m", help="NASDAQ | NYSE | IDX"),
            job: str = typer.Option("premarket", "--job", "-j", help="premarket | intraday | postclose"),
            full_scan: bool = typer.Option(False, "--full-scan", help="Scan seluruh daftar simbol (lambat)"),
            limit: int = typer.Option(0, "--limit", help="Batasi jumlah simbol saat full scan (0 = semua)"),
            no_db: bool = typer.Option(False, "--no-db", help="Jangan simpan ke database")):
    """Jalankan pipeline untuk satu pasar & job."""
    from aldef.pipeline.runner import run_market

    cfg = load_config()
    market = _market_opt(market)
    if job not in ("premarket", "intraday", "postclose"):
        raise typer.BadParameter("job harus premarket | intraday | postclose")
    svc = _services(cfg, no_db)
    tickers = None
    if full_scan:
        tickers = _universe(cfg, market)
        if limit:
            tickers = tickers[:limit]
        typer.echo(f"Full scan {market}: {len(tickers)} simbol (jeda {cfg.settings.providers.request_pause_seconds}s/req)")
    run = run_market(svc, market, job, tickers=tickers)
    _print_run(run, cfg)


def _universe(cfg, market: str) -> list[str]:
    if market == "IDX":
        from aldef.providers.idx_symbols import IdxCsvSymbols

        return IdxCsvSymbols(cfg.data_dir / "idx_emiten.csv").symbols("IDX")["ticker"].tolist()
    from aldef.providers.nasdaqtrader import NasdaqTraderSymbols

    df = NasdaqTraderSymbols().symbols(market)
    return df[~df["is_etf"]]["ticker"].tolist()


def _detect_market(cfg, ticker: str) -> str:
    try:
        return market_for_ticker(ticker, cfg)
    except LookupError:
        from aldef.providers.nasdaqtrader import NasdaqTraderSymbols

        typer.echo(f"{ticker} tidak ada di watchlist; mencari di daftar simbol Nasdaq Trader...")
        src = NasdaqTraderSymbols()
        for m in ("NASDAQ", "NYSE"):
            if ticker in set(src.symbols(m)["ticker"]):
                return m
        raise typer.BadParameter(f"Pasar untuk {ticker} tidak ditemukan; gunakan --market")


@app.command("analyze")
def analyze_cmd(ticker: str = typer.Option(..., "--ticker", "-t", help="mis. AAPL atau BBRI.JK"),
                market: str = typer.Option(None, "--market", "-m", help="Opsional; otomatis dari ticker"),
                as_json: bool = typer.Option(False, "--json", help="Cetak rekomendasi dalam JSON"),
                no_db: bool = typer.Option(False, "--no-db", help="Jangan simpan ke database")):
    """Analisa satu ticker (pipeline penuh) dan tulis laporan."""
    from aldef.pipeline.runner import analyze_single

    cfg = load_config()
    ticker = ticker.upper()
    market = _market_opt(market) if market else _detect_market(cfg, ticker)
    svc = _services(cfg, no_db)
    run = analyze_single(svc, ticker, market)
    if as_json:
        recs = []
        for t in run.tickers:
            if t.recommendation is None:
                continue
            d = t.recommendation.to_json_dict()
            if t.stored_id and not t.created:
                d["id"] = t.stored_id
                typer.secho(f"Catatan: rekomendasi untuk sesi data ini sudah ada sebagai {t.stored_id}; "
                            f"isi di database tidak diubah.", fg="yellow", err=True)
            recs.append(d)
        typer.echo(json.dumps(recs[0] if len(recs) == 1 else recs, indent=2, ensure_ascii=False))
    else:
        _print_run(run, cfg)


@app.command("bearish")
def bearish_cmd(ticker: str = typer.Option(..., "--ticker", "-t", help="mis. AAPL atau BBRI.JK"),
                market: str = typer.Option(None, "--market", "-m", help="Opsional; otomatis dari ticker")):
    """Peringatan bearish untuk investor (death cross, EMA200, struktur turun, MACD, drawdown, RSI)."""
    from aldef.modules import bearish as bearish_mod
    from aldef.web.stock import _bars

    cfg = load_config()
    ticker = ticker.upper()
    market = _market_opt(market) if market else _detect_market(cfg, ticker)
    svc = _services(cfg, True)
    b = bearish_mod.assess(_bars(svc, ticker, market), cfg.bearish, ticker)
    color = {"BEARISH": "red", "WASPADA": "yellow", "AMAN": "green"}.get(b.level)
    typer.secho(f"{ticker} ({market}): {b.level}  skor {b.score if b.score is not None else '-'}", fg=color, bold=True)
    typer.echo(b.advice + (f"  [{b.note}]" if b.note else ""))
    for r in b.rules:
        mark = "●" if r.passed else ("○" if r.value is not None else "–")
        typer.echo(f"  {mark} {r.rule:22} {r.value!s:>12} {r.op} {r.threshold!s:<12} {r.message}")


@app.command("options")
def options_cmd(ticker: str = typer.Option(..., "--ticker", "-t", help="Saham AS, mis. AAPL"),
                market: str = typer.Option(None, "--market", "-m", help="NASDAQ/NYSE; otomatis dari watchlist")):
    """Analisa iron condor, bear call spread, bear put spread (HANYA analisa, tanpa order)."""
    from aldef.web.stock import options_context

    cfg = load_config()
    ticker = ticker.upper()
    market = _market_opt(market) if market else _detect_market(cfg, ticker)
    svc = _services(cfg, True)
    ctx = options_context(svc, ticker, market)
    if ctx["error"]:
        typer.secho(ctx["error"], fg="red")
        raise typer.Exit(1)
    a = ctx["analysis"]
    if a.note:
        typer.secho(a.note, fg="yellow")
        raise typer.Exit(0)
    b = ctx["bearish"]
    typer.echo(f"{ticker} spot {a.spot:.2f} · jatuh tempo {a.expiry} ({a.dte} hari) · IV ATM "
               f"{(a.iv_atm or 0) * 100:.1f}% · expected move ±{a.expected_move or 0:.2f} · bearish {b.level if b else '-'}")
    for st in a.strategies:
        typer.secho(f"\n{st.label} ({st.bias}) — {'LAYAK' if st.feasible else 'TIDAK LAYAK'}  skor {st.score}",
                    fg="green" if st.feasible else "red", bold=True)
        for leg in st.legs:
            typer.echo(f"  {leg.side:4} {leg.kind:4} strike {leg.strike:>9.2f}  bid {leg.bid}  ask {leg.ask}  OI {leg.oi}  vol {leg.volume}")
        if st.max_loss is not None:
            be = " – ".join(f"{x:.2f}" for x in st.breakevens)
            typer.echo(f"  {st.kind} {st.net:.2f}/lembar · max profit {st.max_profit:.2f} · max loss {st.max_loss:.2f} "
                       f"/kontrak · BE {be} · peluang profit ~{st.pop}%")
        for r in st.rules:
            if not r.passed:
                typer.echo(f"    ✗ {r.rule}: {r.value} {r.op} {r.threshold} — {r.message}")
    typer.echo("\nHanya analisa — tidak ada order. Opsi berisiko tinggi.")


@app.command("recs")
def recs_cmd(status: str = typer.Option(None, "--status", "-s", help="PENDING | APPROVED | REJECTED | BLOCKED"),
             market: str = typer.Option(None, "--market", "-m"),
             limit: int = typer.Option(30, "--limit")):
    """Daftar rekomendasi di database."""
    from aldef.core import repo

    cfg = load_config()
    svc = _services(cfg, False)
    rows = repo.list_recommendations(svc.engine, status=status.upper() if status else None,
                                     market=_market_opt(market) if market else None, limit=limit)
    tz = cfg.settings.app.display_timezone
    for r in rows:
        typer.echo(f"{r['id']:38} {fmt_display(r['created_at'], tz)}  {r['market']:6} {r['ticker']:9} "
                   f"{r['action']:5} {r['status']:8} risk={r['risk_verdict']:5} total={r['total_score']}")
    if not rows:
        typer.echo("Tidak ada rekomendasi.")


@app.command("decide")
def decide_cmd(rec_id: str = typer.Argument(..., help="ID rekomendasi"),
               decision: str = typer.Argument(..., help="approve | reject"),
               note: str = typer.Option(None, "--note", help="Catatan keputusan")):
    """Owner approval lewat CLI (PENDING → APPROVED/REJECTED). Tidak mengirim order ke broker."""
    from aldef.core import repo

    mapping = {"approve": "APPROVED", "approved": "APPROVED", "reject": "REJECTED", "rejected": "REJECTED"}
    if decision.lower() not in mapping:
        raise typer.BadParameter("keputusan harus approve atau reject")
    cfg = load_config()
    svc = _services(cfg, False)
    try:
        out = repo.decide(svc.engine, rec_id, mapping[decision.lower()], channel="cli", decided_at=utcnow(),
                          actor="owner", note=note)
    except repo.DecisionError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1)
    svc.events.log("decision", rec_id=rec_id, decision=out["status"], channel="cli", note=note)
    typer.secho(f"{rec_id} → {out['status']}", fg="green")


@app.command("config-check")
def config_check():
    """Validasi semua file config."""
    cfg = load_config()
    typer.echo(f"Config OK (hash {cfg.config_hash})")
    for m in MARKETS:
        typer.echo(f"  {m}: {len(cfg.watchlist.for_market(m))} ticker watchlist, "
                   f"kalender {cfg.settings.markets[m].calendar}, setup {list(cfg.setups.for_market(m))}")
    typer.echo(f"  Modal: mode {cfg.risk.capital.mode}, risiko per trade "
               f"{ {m: cfg.risk.markets[m].max_loss_per_trade_pct for m in MARKETS} }%")


@app.command("calendar")
def calendar(market: str = typer.Option(..., "--market", "-m", help="NASDAQ | NYSE | IDX"),
             days: int = typer.Option(5, help="Jumlah sesi ke depan")):
    """Tampilkan sesi bursa berikutnya beserta jadwal job (dalam WIB)."""
    cfg = load_config()
    market = _market_opt(market)
    cal = for_market(market, cfg.settings)
    tz = cfg.settings.app.display_timezone
    jobs = cfg.settings.jobs
    at = utcnow()
    typer.echo(f"{market} ({cal.code}) - sekarang {fmt_display(at, tz)}, {'BUKA' if cal.is_open(at) else 'tutup'}")
    for _ in range(days):
        st = cal.next_session(at)
        jt = cal.job_times(st.session, jobs.premarket.minutes_before_open, jobs.postclose.minutes_after_close)
        typer.echo(f"  {st.session}  open {fmt_display(st.open_utc, tz)}  close {fmt_display(st.close_utc, tz)}"
                   f"  | premarket {fmt_display(jt['premarket'], tz)}  postclose {fmt_display(jt['postclose'], tz)}")
        at = st.close_utc + timedelta(minutes=1)


@symbols_app.command("update")
def symbols_update(market: str = typer.Option(..., "--market", "-m")):
    """Perbarui tabel instruments dari Nasdaq Trader (AS) atau data/idx_emiten.csv (IDX)."""
    from aldef.core import repo

    cfg = load_config()
    market = _market_opt(market)
    svc = _services(cfg, False)
    now = utcnow()
    if market == "IDX":
        from aldef.providers.idx_symbols import IdxCsvSymbols

        df, source = IdxCsvSymbols(cfg.data_dir / "idx_emiten.csv").symbols("IDX"), "idx_emiten.csv"
    else:
        from aldef.providers.nasdaqtrader import NasdaqTraderSymbols

        df, source = NasdaqTraderSymbols().symbols(market), "nasdaqtrader"
    mr = cfg.risk.markets[market]
    for r in df.to_dict("records"):
        repo.upsert_instrument(svc.engine, ticker=r["ticker"], market=market, exchange=r["exchange"],
                               name=(r.get("name") or "")[:255] or None, sector=r.get("sector") or None,
                               industry=None, board=r.get("board") or None,
                               currency=cfg.settings.markets[market].currency, unit=mr.unit,
                               lot_size=mr.lot_size, is_etf=bool(r["is_etf"]), source=source, updated_at=now)
    svc.events.log("symbols_updated", market=market, count=len(df), source=source)
    typer.echo(f"{len(df)} simbol {market} disimpan (sumber {source})")


def _telegram():
    from aldef.notify.telegram import TelegramClient, TelegramEnv

    env = TelegramEnv.load()
    if not env.token:
        typer.secho("TELEGRAM_BOT_TOKEN belum di-set di .env", fg="red", err=True)
        raise typer.Exit(2)
    return env, TelegramClient(env.token)


@telegram_app.command("test")
def telegram_test():
    """Kirim pesan uji ke TELEGRAM_OWNER_CHAT_ID."""
    from aldef.notify.telegram import DISCLAIMER, TelegramError

    load_config()
    env, client = _telegram()
    if not env.owner_chat_id:
        typer.secho("TELEGRAM_OWNER_CHAT_ID belum di-set. Kirim /start ke bot lalu jalankan "
                    "`aldef telegram poll` untuk melihat chat ID Anda.", fg="yellow", err=True)
        raise typer.Exit(2)
    try:
        client.send_message(env.owner_chat_id, "✅ Aldef Market Reader terhubung.\n" + DISCLAIMER)
    except TelegramError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1)
    typer.secho("Pesan uji terkirim.", fg="green")


@telegram_app.command("set-webhook")
def telegram_set_webhook():
    """Daftarkan webhook ke <public_base_url>/telegram/webhook (butuh TELEGRAM_WEBHOOK_SECRET)."""
    import secrets

    cfg = load_config()
    env, client = _telegram()
    if not env.webhook_secret:
        typer.secho("TELEGRAM_WEBHOOK_SECRET belum di-set. Tambahkan ke .env, contoh nilai acak:\n"
                    f"TELEGRAM_WEBHOOK_SECRET={secrets.token_urlsafe(32)}", fg="yellow", err=True)
        raise typer.Exit(2)
    base = (cfg.settings.app.public_base_url or "").rstrip("/")
    if not base.startswith("https://"):
        typer.secho("settings.app.public_base_url harus https://...", fg="red", err=True)
        raise typer.Exit(2)
    url = f"{base}/telegram/webhook"
    client.set_webhook(url, env.webhook_secret)
    typer.secho(f"Webhook terdaftar: {url}", fg="green")


@telegram_app.command("delete-webhook")
def telegram_delete_webhook():
    """Hapus webhook (wajib sebelum `telegram poll`)."""
    load_config()
    _, client = _telegram()
    client.delete_webhook()
    typer.echo("Webhook dihapus.")


@telegram_app.command("info")
def telegram_info():
    """Status webhook di sisi Telegram (URL, update tertunda, error terakhir)."""
    load_config()
    _, client = _telegram()
    info = client.webhook_info()
    for k in ("url", "pending_update_count", "last_error_date", "last_error_message"):
        typer.echo(f"{k}: {info.get(k)}")


@telegram_app.command("poll")
def telegram_poll():
    """Long polling (uji lokal tanpa webhook). Perintah dari chat selain pemilik diabaikan."""
    from aldef.notify.telegram import BotContext, poll

    cfg = load_config()
    env, client = _telegram()
    svc = _services(cfg, False)
    if not env.owner_chat_id:
        typer.echo("TELEGRAM_OWNER_CHAT_ID kosong: kirim pesan apa saja ke bot, chat ID akan tampil di sini.")
        offset = None
        while True:
            for u in client.get_updates(offset):
                offset = u["update_id"] + 1
                chat = (u.get("message") or {}).get("chat") or {}
                typer.echo(f"chat_id={chat.get('id')} ({chat.get('username') or chat.get('first_name')})")
    typer.echo("Polling... (Ctrl+C untuk berhenti)")
    poll(BotContext(cfg=cfg, engine=svc.engine, client=client, owner_chat_id=env.owner_chat_id, events=svc.events))


def _after_run_hook():
    """Hook notifikasi setelah job terjadwal (Telegram, bila dikonfigurasi)."""
    try:
        from aldef.notify.telegram import notify_run
    except ImportError:  # pragma: no cover
        return None
    return notify_run


@scheduler_app.command("tick")
def scheduler_tick(market: list[str] = typer.Option(None, "--market", "-m", help="Batasi pasar (bisa berulang)"),
                   dry_run: bool = typer.Option(False, "--dry-run", help="Tampilkan job jatuh tempo tanpa menjalankan")):
    """Satu putaran scheduler — pasang di cron tiap 5 menit."""
    from aldef.pipeline.scheduler import tick

    cfg = load_config()
    svc = _services(cfg, False)
    markets = [_market_opt(m) for m in market] if market else None
    res = tick(svc, markets=markets, dry_run=dry_run, after_run=None if dry_run else _after_run_hook())
    tz = cfg.settings.app.display_timezone
    if not res:
        typer.echo(f"{fmt_display(utcnow(), tz)}: tidak ada job jatuh tempo")
    for r in res:
        line = (f"{r.job.market:6} {r.job.job:9} sesi {r.job.session} slot {r.job.slot:4} "
                f"(jatuh tempo {fmt_display(r.job.due_at, tz)}) -> {r.status}")
        if r.run_id:
            line += f" run={r.run_id} rekomendasi={r.recommendations}"
        if r.error:
            line += f" error={r.error}"
        typer.secho(line, fg={"ok": "green", "error": "red"}.get(r.status))


@scheduler_app.command("loop")
def scheduler_loop(interval: int = typer.Option(None, "--interval", help="Detik antar tick (default dari config)")):
    """Jalankan tick terus-menerus (untuk Docker/VPS). Di cPanel gunakan cron + `scheduler tick`."""
    from aldef.pipeline.scheduler import loop

    cfg = load_config()
    secs = interval or cfg.settings.scheduler.loop_interval_seconds
    typer.echo(f"Scheduler loop tiap {secs} detik (Ctrl+C untuk berhenti)")
    loop(lambda: _services(load_config(), False), secs, after_run=_after_run_hook())


@scheduler_app.command("status")
def scheduler_status(limit: int = typer.Option(10, "--limit")):
    """Jadwal job berikutnya (WIB) dan riwayat job terjadwal."""
    import sqlalchemy as sa

    from aldef.core import schema
    from aldef.pipeline.scheduler import upcoming

    cfg = load_config()
    tz = cfg.settings.app.display_timezone
    typer.echo("Jadwal berikutnya:")
    for j in upcoming(cfg, n=2)[:9]:
        typer.echo(f"  {fmt_display(j.due_at, tz)}  {j.market:6} {j.job:9} sesi {j.session}")
    svc = _services(cfg, False)
    t = schema.scheduled_jobs
    with svc.engine.connect() as conn:
        rows = conn.execute(sa.select(t).order_by(t.c.started_at.desc()).limit(limit)).all()
    typer.echo("Riwayat:")
    for r in rows:
        typer.echo(f"  {fmt_display(r.started_at, tz)}  {r.market:6} {r.job:9} sesi {r.session_date} "
                   f"{r.status:7} {r.run_id or ''} {r.error or ''}")
    if not rows:
        typer.echo("  (belum ada)")


@app.command("backtest")
def backtest_cmd(market: str = typer.Option(..., "--market", "-m", help="NASDAQ | NYSE | IDX"),
                 setup: list[str] = typer.Option(None, "--setup", "-s", help="Batasi setup (bisa berulang)"),
                 ticker: list[str] = typer.Option(None, "--ticker", "-t", help="Batasi ticker (default watchlist)"),
                 years: float = typer.Option(None, "--years", help="Panjang histori (default config)"),
                 no_db: bool = typer.Option(False, "--no-db", help="Jangan simpan ke database")):
    """Backtest setiap setup per pasar (biaya & slippage dari config/evaluation.yaml)."""
    from aldef.evaluation import backtest
    from aldef.evaluation import report as perf_report

    cfg = load_config()
    market = _market_opt(market)
    svc = _services(cfg, no_db)
    typer.echo(f"Backtest {market}: mengambil histori {years or cfg.evaluation.backtest.years} tahun ...")
    results = backtest.run_backtest(cfg, svc.md, market, setup_names=setup or None,
                                    tickers=[t.upper() for t in ticker] if ticker else None, years=years,
                                    engine=svc.engine, events=svc.events)
    def f(v, d=2, suffix=""):
        return "-" if v is None else f"{v:.{d}f}{suffix}"

    for r in results:
        m, b = r.metrics, r.benchmark
        typer.echo("")
        typer.secho(f"{market} · {r.setup}  ({r.period_start} → {r.period_end}, {len(r.tickers)} ticker)", bold=True)
        typer.echo(f"  trade {m['trades']} · win rate {f(m['win_rate_pct'], 1, '%')} · rata-rata R {f(m['avg_r'])} · "
                   f"expectancy {f(m['expectancy_pct'], 2, '%')}/trade · profit factor {f(m['profit_factor'])}")
        typer.echo(f"  max drawdown {f(m['max_drawdown_r'], 1, 'R')} / {f(m['max_drawdown_pct'], 1, '%')} · "
                   f"total return {f(m['total_return_pct'], 1, '%')} (risiko {m.get('risk_per_trade_pct', '-')}%/trade)"
                   f" · posisi masih terbuka {len(r.open_trades)}")
        typer.echo(f"  benchmark {b['symbol']} buy & hold: {f(b['return_pct'], 1, '%')} "
                   f"(max drawdown {f(b['max_drawdown_pct'], 1, '%')}) {b.get('note', '')}")
        if r.skipped:
            typer.echo(f"  sinyal dilewati: {r.skipped}")
        if r.data_issues:
            typer.secho(f"  data bermasalah ({len(r.data_issues)} ticker, tidak ikut diuji): "
                        f"{', '.join(sorted(r.data_issues))} — detail di logs/ & tabel backtest_runs", fg="yellow")
    if svc.engine is not None:
        for p in perf_report.write(perf_report.build(svc.engine, cfg, svc.md), cfg):
            typer.echo(f"Laporan: {p}")
    typer.echo("\nCatatan: hasil backtest bukan jaminan kinerja masa depan.")


@paper_app.command("sync")
def paper_sync():
    """Perbarui paper trading: buka posisi dari BUY APPROVED, cek stop/target/timeout/SELL."""
    from aldef.evaluation import paper

    cfg = load_config()
    svc = _services(cfg, False)
    res = paper.sync(svc)
    typer.echo(f"Dibuka: {res.opened or '-'} · ditutup: {res.closed or '-'} · masih terbuka: {res.still_open}")
    for s in res.skipped:
        typer.secho(f"  {s}", fg="yellow")


@paper_app.command("list")
def paper_list(status: str = typer.Option(None, "--status", help="open | closed")):
    """Daftar posisi paper trading."""
    from aldef.evaluation import paper

    cfg = load_config()
    svc = _services(cfg, False)
    tz = cfg.settings.app.display_timezone
    rows = paper.trades(svc.engine, status)
    for t in rows:
        typer.echo(f"{t['ticker']:9} {t['market']:6} {t['status']:6} entry {t['entry_price']:.4g} stop {t['stop_loss']:.4g} "
                   f"target {t['target']:.4g} · {fmt_display(t['entry_at'], tz)}"
                   + (f" → {t['exit_reason']} R={t['r_multiple']:.2f}" if t["status"] == "closed" and t["r_multiple"] is not None else ""))
    if not rows:
        typer.echo("Belum ada posisi paper. Approve rekomendasi BUY lalu jalankan `aldef paper sync`.")


@app.command("performance")
def performance_cmd():
    """Tulis laporan kinerja (paper trading + backtest terakhir + benchmark)."""
    from aldef.evaluation import report as perf_report

    cfg = load_config()
    svc = _services(cfg, False)
    ctx = perf_report.build(svc.engine, cfg, svc.md)
    o = ctx["overall"]

    def f(v, d=2, suffix=""):
        return "-" if v is None else f"{v:.{d}f}{suffix}"

    typer.echo(f"Paper trading: {o['trades']} trade selesai · win rate {f(o['win_rate_pct'], 1, '%')} · "
               f"rata-rata R {f(o['avg_r'])} · max drawdown {f(o['max_drawdown_pct'], 1, '%')} · "
               f"posisi terbuka {len(ctx['open'])}")
    for b in ctx["backtests"]:
        m = b["metrics"]
        typer.echo(f"Backtest {b['market']:6} {b['setup']:16} trade {m['trades']:4} · win {f(m['win_rate_pct'], 1, '%'):>6} · "
                   f"R {f(m['avg_r']):>6} · total {f(m['total_return_pct'], 1, '%'):>7} · "
                   f"vs {b['benchmark']['symbol']} {f(b['benchmark']['return_pct'], 1, '%')} · {len(b['tickers'])} ticker")
    for p in perf_report.write(ctx, cfg):
        typer.echo(f"Laporan: {p}")


@app.command("refresh-job", hidden=True)
def refresh_job_cmd(job_id: int = typer.Argument(..., help="ID baris scheduled_jobs (job=manual)")):
    """Internal: dijalankan di latar belakang oleh tombol Refresh dashboard."""
    from aldef.pipeline import refresh

    cfg = load_config()
    svc = _services(cfg, False)
    res = refresh.execute(svc, job_id)
    typer.echo(f"{fmt_display(utcnow(), cfg.settings.app.display_timezone)} refresh-job {res}")


@app.command("web")
def web_cmd(host: str = typer.Option("127.0.0.1", "--host"), port: int = typer.Option(8000, "--port"),
            reload: bool = typer.Option(False, "--reload")):
    """Jalankan dashboard (uvicorn) — untuk lokal/Docker. Di cPanel pakai passenger_wsgi.py."""
    import uvicorn

    uvicorn.run("aldef.web.app:app", host=host, port=port, reload=reload, proxy_headers=True)


@db_app.command("check")
def db_check():
    """Cek koneksi database, revisi skema, dan jumlah baris per tabel."""
    import sqlalchemy as sa

    from aldef.core import schema
    from aldef.core.db import current_revision, head_revision, make_engine

    cfg = load_config()
    typer.echo(f"Folder project : {cfg.root}")
    try:
        url = sa.engine.make_url(cfg.database_url())
    except RuntimeError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2)
    typer.echo(f"Database       : {url.drivername} user={url.username} host={url.host}:{url.port} db={url.database}")
    engine = make_engine(str(url.render_as_string(hide_password=False)))
    try:
        with engine.connect() as conn:
            version = conn.execute(sa.text("SELECT VERSION()" if engine.dialect.name == "mysql"
                                           else "SELECT sqlite_version()")).scalar()
    except Exception as exc:
        typer.secho(f"Koneksi GAGAL: {exc.__class__.__name__}: {str(exc).splitlines()[0]}", fg="red", err=True)
        raise typer.Exit(1)
    typer.secho(f"Koneksi OK     : server {version}", fg="green")
    cur, head = current_revision(engine), head_revision()
    if cur != head:
        typer.secho(f"Skema          : revisi {cur}, terbaru {head} -> jalankan: aldef db upgrade", fg="yellow")
        raise typer.Exit(1)
    typer.secho(f"Skema          : revisi {cur} (terbaru)", fg="green")
    with engine.connect() as conn:
        for t in schema.metadata.sorted_tables:
            n = conn.execute(sa.select(sa.func.count()).select_from(t)).scalar()
            typer.echo(f"  {t.name:16} {n:>8} baris")


@db_app.command("upgrade")
def db_upgrade():
    """Jalankan migrasi skema ke versi terbaru."""
    from aldef.core.db import current_revision, make_engine, upgrade

    cfg = load_config()
    try:
        engine = make_engine(cfg.database_url())
        upgrade(engine)
    except Exception as exc:
        typer.secho(f"Migrasi GAGAL: {exc.__class__.__name__}: {str(exc).splitlines()[0]}\n"
                    f"Cek dulu koneksi dengan: aldef db check", fg="red", err=True)
        raise typer.Exit(1)
    typer.secho(f"Skema database pada revisi {current_revision(engine)} ({engine.dialect.name})", fg="green")


if __name__ == "__main__":
    app()
