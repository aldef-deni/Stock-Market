"""Bot Telegram — ringkasan run, tombol Approve/Reject, perintah /status /watchlist /report /pending.

- Memakai Telegram Bot API langsung (httpx). Tidak ada AI, tidak ada koneksi broker.
- HANYA melayani TELEGRAM_OWNER_CHAT_ID; update dari chat lain diabaikan & dicatat.
- Mode webhook (cPanel/dashboard: POST /telegram/webhook) atau polling (`aldef telegram poll`).
- Keputusan lewat tombol memakai aturan yang sama dengan CLI/dashboard (repo.decide):
  hanya PENDING → APPROVED/REJECTED; BLOCKED tidak bisa di-approve.

Env: TELEGRAM_BOT_TOKEN, TELEGRAM_OWNER_CHAT_ID, TELEGRAM_WEBHOOK_SECRET (untuk webhook).
"""

from __future__ import annotations

import html
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from aldef.core import repo, schema
from aldef.core.timeutil import fmt_display, parse_iso_utc, utcnow
from aldef.reporting.render import money

API = "https://api.telegram.org/bot{token}/{method}"
DISCLAIMER = "<i>Alat bantu riset, bukan saran keuangan.</i>"
CB_APPROVE, CB_REJECT = "ap:", "rj:"


class TelegramError(RuntimeError):
    pass


class TelegramClient:
    def __init__(self, token: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 30.0):
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN kosong")
        self.token = token
        self.http = httpx.Client(timeout=timeout, transport=transport)

    def call(self, method: str, **params) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        try:
            r = self.http.post(API.format(token=self.token, method=method), json=params)
            data = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TelegramError(f"{method} gagal: {exc.__class__.__name__}") from None
        if not data.get("ok"):
            raise TelegramError(f"{method} ditolak: {data.get('description', r.status_code)}")
        return data["result"]

    def send_message(self, chat_id, text: str, reply_markup: dict | None = None) -> dict:
        return self.call("sendMessage", chat_id=chat_id, text=text[:4096], parse_mode="HTML",
                         disable_web_page_preview=True, reply_markup=reply_markup)

    def edit_message_text(self, chat_id, message_id, text: str, reply_markup: dict | None = None) -> dict:
        return self.call("editMessageText", chat_id=chat_id, message_id=message_id, text=text[:4096],
                         parse_mode="HTML", disable_web_page_preview=True, reply_markup=reply_markup)

    def answer_callback(self, callback_id: str, text: str) -> Any:
        return self.call("answerCallbackQuery", callback_query_id=callback_id, text=text[:200])

    def send_document(self, chat_id, path: Path, caption: str = "") -> dict:
        try:
            with open(path, "rb") as f:
                r = self.http.post(API.format(token=self.token, method="sendDocument"),
                                   data={"chat_id": str(chat_id), "caption": caption[:1024], "parse_mode": "HTML"},
                                   files={"document": (Path(path).name, f)})
            data = r.json()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            raise TelegramError(f"sendDocument gagal: {exc.__class__.__name__}") from None
        if not data.get("ok"):
            raise TelegramError(f"sendDocument ditolak: {data.get('description')}")
        return data["result"]

    def set_webhook(self, url: str, secret_token: str) -> Any:
        return self.call("setWebhook", url=url, secret_token=secret_token,
                         allowed_updates=["message", "callback_query"], drop_pending_updates=False)

    def delete_webhook(self) -> Any:
        return self.call("deleteWebhook")

    def webhook_info(self) -> dict:
        return self.call("getWebhookInfo")

    def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        return self.call("getUpdates", offset=offset, timeout=timeout, allowed_updates=["message", "callback_query"])


# --- konfigurasi -------------------------------------------------------------------------
@dataclass
class TelegramEnv:
    token: str
    owner_chat_id: str
    webhook_secret: str

    @classmethod
    def load(cls) -> "TelegramEnv":
        return cls(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
                   os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip(),
                   os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip())

    @property
    def configured(self) -> bool:
        return bool(self.token and self.owner_chat_id)


# --- format pesan ------------------------------------------------------------------------
def _e(v) -> str:
    return html.escape(str(v), quote=False)


def keyboard(rec_id: str) -> dict:
    return {"inline_keyboard": [[{"text": "✅ Approve", "callback_data": CB_APPROVE + rec_id},
                                 {"text": "❌ Reject", "callback_data": CB_REJECT + rec_id}]]}


def format_recommendation(r: dict, tz: str = "Asia/Jakarta") -> str:
    """`r` = Recommendation.to_json_dict() atau baris tabel recommendations."""
    ccy = r["currency"]
    sc = r.get("scores") or {}
    df = r.get("data_freshness") or {}
    as_of = df.get("as_of")
    as_of_txt = fmt_display(parse_iso_utc(as_of), tz) if as_of else "-"
    failed = [x for x in (r.get("risk_reasons") or []) if not x.get("passed")]
    lines = [
        f"<b>{_e(r['action'])} {_e(r['ticker'])}</b> ({_e(r['market'])}) · {_e(r.get('setup') or '-')}",
        f"Entry {money(r.get('entry'), ccy)} · Stop {money(r.get('stop_loss'), ccy)} · "
        f"Target {money(r.get('target'), ccy)}",
        f"Qty {r.get('quantity')} {_e(r.get('unit'))} · Max loss {money(r.get('max_loss'), ccy)}"
        + (f" ({money(r.get('max_loss_idr'), 'IDR')})" if r.get("max_loss_idr") and ccy != "IDR" else "")
        + (f" · R:R {r['reward_risk']:.2f}" if r.get("reward_risk") else ""),
        f"Skor total <b>{sc.get('total', 0):.1f}</b> (market {sc.get('market', 0):.0f}, "
        f"trading {sc.get('trading', 0):.0f}, news {sc.get('news', 0):.0f}, portfolio {sc.get('portfolio', 0):.0f}"
        + (f", valuasi {sc['valuation']:.0f}" if sc.get("valuation") is not None else "") + ")",
        f"Risk: <b>{_e(r['risk_verdict'])}</b>"
        + (" — " + ", ".join(_e(x["rule"].removeprefix("risk.")) for x in failed[:6]) if failed else ""),
        f"Data: {_e(df.get('provider', '-'))} · {as_of_txt} · {_e(df.get('status', '-'))}",
        f"Status: <b>{_e(r['status'])}</b> · ID <code>{_e(r['id'])}</code>",
        DISCLAIMER,
    ]
    return "\n".join(lines)


def format_run_summary(run, tz: str) -> str:
    recs = run.recommendations
    pending = [r for r in recs if r.status.value == "PENDING"]
    blocked = [r for r in recs if r.status.value == "BLOCKED"]
    lines = [f"<b>{_e(run.market)} · {_e(run.job)}</b> · {fmt_display(run.started_at, tz)}"]
    if run.regime:
        lines.append(f"Regime: <b>{_e(run.regime.regime.value)}</b> (skor {run.regime.score:.1f}) — "
                     f"{_e(run.regime.reason)}")
    if run.usdidr is not None:
        lines.append(f"USD/IDR: {run.usdidr.value or '-'} ({_e(run.usdidr.freshness.value)})")
    lines.append(f"Rekomendasi: {len(recs)} · PENDING {len(pending)} · BLOCKED {len(blocked)}")
    for r in blocked[:8]:
        reasons = [x.rule.removeprefix("risk.") for x in r.risk_reasons if not x.passed]
        lines.append(f"  ⛔ {_e(r.action.value)} {_e(r.ticker)}: {_e(', '.join(reasons[:4]))}")
    issues = [t.ticker for t in run.tickers if t.error or (t.bars is not None and t.bars.freshness.value != "ok")]
    if issues:
        lines.append(f"Data bermasalah: {_e(', '.join(issues[:10]))}")
    if run.errors:
        lines.append(f"Error: {len(run.errors)} (lihat log)")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


# --- notifikasi setelah run -----------------------------------------------------------------
def _record(engine: Engine | None, *, kind: str, status: str, rec_id: str | None = None, chat_id=None,
            message_id=None, error: str | None = None) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        conn.execute(schema.notifications.insert().values(
            recommendation_id=rec_id, channel="telegram", kind=kind, chat_id=str(chat_id) if chat_id else None,
            message_id=str(message_id) if message_id else None, status=status, error=error, sent_at=utcnow()))


def already_notified(engine: Engine | None, rec_id: str) -> bool:
    if engine is None:
        return False
    t = schema.notifications
    with engine.connect() as conn:
        return conn.execute(sa.select(t.c.id).where(t.c.recommendation_id == rec_id, t.c.status == "sent")
                            .limit(1)).first() is not None


def notify_run(svc, run, *, client: TelegramClient | None = None, env: TelegramEnv | None = None) -> int:
    """Kirim ringkasan run + rekomendasi PENDING baru (dengan tombol). Return jumlah pesan terkirim."""
    tcfg = svc.cfg.settings.notifications.telegram
    env = env or TelegramEnv.load()
    if not tcfg.enabled or not env.configured:
        return 0
    client = client or TelegramClient(env.token)
    tz = svc.cfg.settings.app.display_timezone
    sent = 0
    budget = tcfg.max_messages_per_run
    if tcfg.send_run_summary:
        try:
            m = client.send_message(env.owner_chat_id, format_run_summary(run, tz))
            _record(svc.engine, kind="summary", status="sent", chat_id=env.owner_chat_id, message_id=m["message_id"])
            sent += 1
        except TelegramError as exc:
            _record(svc.engine, kind="summary", status="error", error=str(exc))
            svc.events.log("telegram_error", "ERROR", run_id=run.run_id, error=str(exc))
    for t in run.tickers:
        r = t.recommendation
        if r is None or sent >= budget:
            continue
        rec_id = t.stored_id or r.id
        if r.status.value != "PENDING" or r.action.value not in tcfg.notify_actions:
            continue
        if not t.created or already_notified(svc.engine, rec_id):
            continue  # rekomendasi lama (sesi data sama) tidak dikirim ulang
        d = r.to_json_dict()
        d["id"] = rec_id
        try:
            m = client.send_message(env.owner_chat_id, format_recommendation(d, tz), keyboard(rec_id))
            _record(svc.engine, kind="recommendation", status="sent", rec_id=rec_id, chat_id=env.owner_chat_id,
                    message_id=m["message_id"])
            sent += 1
        except TelegramError as exc:
            _record(svc.engine, kind="recommendation", status="error", rec_id=rec_id, error=str(exc))
            svc.events.log("telegram_error", "ERROR", run_id=run.run_id, ticker=r.ticker, error=str(exc))
    svc.events.log("telegram_notified", run_id=run.run_id, messages=sent)
    return sent


# --- penanganan update (webhook / polling) ---------------------------------------------------
@dataclass
class BotContext:
    cfg: Any                       # AppConfig
    engine: Engine
    client: TelegramClient
    owner_chat_id: str
    events: Any = None
    now_fn: Callable = utcnow


HELP = ("<b>Aldef Market Reader</b>\n"
        "/status — regime pasar, jumlah PENDING, job terakhir\n"
        "/pending — rekomendasi yang menunggu keputusan (dengan tombol)\n"
        "/watchlist — daftar watchlist per pasar\n"
        "/report [IDX|NASDAQ|NYSE] — laporan terbaru (HTML)\n\n" + DISCLAIMER)


def _log(ctx: BotContext, type_: str, level: str = "INFO", **kw):
    if ctx.events:
        ctx.events.log(type_, level, **kw)


def handle_update(update: dict, ctx: BotContext) -> str:
    """Proses satu update Telegram. Return label hasil (untuk log/test)."""
    if "callback_query" in update:
        return _handle_callback(update["callback_query"], ctx)
    msg = update.get("message") or {}
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    if chat_id != ctx.owner_chat_id:
        _log(ctx, "telegram_unauthorized", "WARNING", chat_id=chat_id)
        return "ignored"
    text = (msg.get("text") or "").strip()
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()
    tz = ctx.cfg.settings.app.display_timezone
    if cmd in ("/start", "/help"):
        ctx.client.send_message(chat_id, HELP + f"\n\nChat ID Anda: <code>{_e(chat_id)}</code>")
        return "help"
    if cmd == "/status":
        ctx.client.send_message(chat_id, status_text(ctx.engine, tz))
        return "status"
    if cmd == "/watchlist":
        wl = ctx.cfg.watchlist
        lines = ["<b>Watchlist</b>"] + [f"{m}: {_e(', '.join(wl.for_market(m)))}" for m in ("IDX", "NASDAQ", "NYSE")]
        ctx.client.send_message(chat_id, "\n".join(lines))
        return "watchlist"
    if cmd == "/pending":
        rows = repo.list_recommendations(ctx.engine, status="PENDING", limit=10)
        if not rows:
            ctx.client.send_message(chat_id, "Tidak ada rekomendasi PENDING.")
        for r in rows:
            ctx.client.send_message(chat_id, format_recommendation(_row_to_dict(r), tz), keyboard(r["id"]))
        return "pending"
    if cmd == "/report":
        return _send_report(ctx, chat_id, arg.strip().upper() or None)
    ctx.client.send_message(chat_id, "Perintah tidak dikenal.\n\n" + HELP)
    return "unknown"


def _row_to_dict(row: dict) -> dict:
    return dict(row)


def _handle_callback(cb: dict, ctx: BotContext) -> str:
    chat_id = str(((cb.get("message") or {}).get("chat") or {}).get("id", ""))
    user_id = str((cb.get("from") or {}).get("id", ""))
    if chat_id != ctx.owner_chat_id or user_id != ctx.owner_chat_id:
        _log(ctx, "telegram_unauthorized", "WARNING", chat_id=chat_id, user_id=user_id)
        ctx.client.answer_callback(cb["id"], "Tidak diizinkan.")
        return "ignored"
    data = cb.get("data") or ""
    if data.startswith(CB_APPROVE):
        decision, rec_id = "APPROVED", data[len(CB_APPROVE):]
    elif data.startswith(CB_REJECT):
        decision, rec_id = "REJECTED", data[len(CB_REJECT):]
    else:
        ctx.client.answer_callback(cb["id"], "Aksi tidak dikenal.")
        return "unknown"
    try:
        repo.decide(ctx.engine, rec_id, decision, channel="telegram", decided_at=ctx.now_fn(),
                    actor=f"telegram:{user_id}")
    except repo.DecisionError as exc:
        ctx.client.answer_callback(cb["id"], str(exc))
        _log(ctx, "decision_refused", "WARNING", rec_id=rec_id, decision=decision, reason=str(exc))
        return "refused"
    _log(ctx, "decision", rec_id=rec_id, decision=decision, channel="telegram")
    ctx.client.answer_callback(cb["id"], f"{rec_id} → {decision}")
    row = repo.get_recommendation(ctx.engine, rec_id)
    msg = cb.get("message") or {}
    if row and msg.get("message_id"):
        try:  # tampilkan status baru, hapus tombol
            ctx.client.edit_message_text(chat_id, msg["message_id"],
                                         format_recommendation(_row_to_dict(row), ctx.cfg.settings.app.display_timezone))
        except TelegramError:
            pass
    return decision.lower()


def status_text(engine: Engine, tz: str) -> str:
    lines = ["<b>Status</b>"]
    for r in repo.latest_regimes(engine):
        lines.append(f"{_e(r['market'])}: <b>{_e(r['regime'])}</b> (skor {r['score']:.1f}) · "
                     f"{fmt_display(r['created_at'], tz)}")
    t = schema.recommendations
    with engine.connect() as conn:
        counts = dict(conn.execute(sa.select(t.c.status, sa.func.count()).group_by(t.c.status)).all())
        j = schema.scheduled_jobs
        jobs = conn.execute(sa.select(j).order_by(j.c.started_at.desc()).limit(5)).all()
    lines.append("Rekomendasi: " + " · ".join(f"{k} {v}" for k, v in sorted(counts.items())) if counts
                 else "Rekomendasi: belum ada")
    if jobs:
        lines.append("Job terakhir:")
        lines += [f"  {fmt_display(x.started_at, tz)} {_e(x.market)} {_e(x.job)} — {_e(x.status)}" for x in jobs]
    return "\n".join(lines)


def latest_report(reports_dir: Path, market: str | None) -> Path | None:
    files = sorted(Path(reports_dir).glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True)
    if market:
        files = [f for f in files if f"_{market}_" in f.name]
    return files[0] if files else None


def _send_report(ctx: BotContext, chat_id: str, market: str | None) -> str:
    if market and market not in ("IDX", "NASDAQ", "NYSE"):
        ctx.client.send_message(chat_id, "Pasar harus IDX, NASDAQ, atau NYSE.")
        return "report_bad_market"
    path = latest_report(ctx.cfg.reports_dir, market)
    if path is None:
        ctx.client.send_message(chat_id, "Belum ada laporan.")
        return "report_none"
    ctx.client.send_document(chat_id, path, caption=f"Laporan {_e(path.stem)}\n{DISCLAIMER}")
    return "report"


def poll(ctx: BotContext, *, max_rounds: int | None = None) -> None:  # pragma: no cover - loop jaringan
    """Long polling (untuk uji lokal / server tanpa webhook). Hapus webhook dulu."""
    offset = None
    n = 0
    while max_rounds is None or n < max_rounds:
        try:
            updates = ctx.client.get_updates(offset)
        except TelegramError as exc:
            _log(ctx, "telegram_poll_error", "WARNING", error=str(exc))
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                handle_update(u, ctx)
            except Exception as exc:
                _log(ctx, "telegram_handler_error", "ERROR", error=repr(exc))
        n += 1
