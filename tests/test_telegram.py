"""Bot Telegram dengan transport palsu: notifikasi run, tombol Approve/Reject, perintah, keamanan."""

import json
from datetime import datetime, timezone

import httpx
import pytest
import sqlalchemy as sa

from aldef.core import repo, schema
from aldef.notify import telegram as tg
from aldef.pipeline.runner import run_market

UTC = timezone.utc
NOW = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)
OWNER = "111"


class FakeTelegram:
    """Merekam semua panggilan Bot API dan membalas sukses."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.next_id = 100

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if request.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(request.content or b"{}")
        else:
            body = {"multipart": True}
        self.calls.append((method, body))
        self.next_id += 1
        result = {"message_id": self.next_id} if method in ("sendMessage", "sendDocument", "editMessageText") else True
        return httpx.Response(200, json={"ok": True, "result": result})

    def client(self):
        return tg.TelegramClient("TEST:TOKEN", transport=httpx.MockTransport(self.handler))

    def methods(self):
        return [m for m, _ in self.calls]


@pytest.fixture()
def fake():
    return FakeTelegram()


@pytest.fixture()
def env():
    return tg.TelegramEnv("TEST:TOKEN", OWNER, "secret")


def _breakout_frames():
    from tests.test_pipeline import frames
    return frames()


@pytest.fixture()
def run_with_buy(make_svc_factory):
    svc = make_svc_factory(NOW, frames=_breakout_frames())
    run = run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])
    assert run.recommendations and run.recommendations[0].status.value == "PENDING"
    return svc, run


def ctx(svc, fake):
    return tg.BotContext(cfg=svc.cfg, engine=svc.engine, client=fake.client(), owner_chat_id=OWNER,
                         events=svc.events, now_fn=lambda: NOW)


# --- notifikasi -------------------------------------------------------------------------------
def test_notify_run_sends_summary_and_buttons(run_with_buy, fake, env):
    svc, run = run_with_buy
    n = tg.notify_run(svc, run, client=fake.client(), env=env)
    assert n == 2
    (m1, b1), (m2, b2) = fake.calls
    assert m1 == "sendMessage" and "NASDAQ · premarket" in b1["text"] and "PENDING 1" in b1["text"]
    rec_id = run.tickers[0].stored_id
    assert "BUY BRKO" in b2["text"] and rec_id in b2["text"] and "bukan saran keuangan" in b2["text"]
    buttons = b2["reply_markup"]["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == [f"ap:{rec_id}", f"rj:{rec_id}"]
    assert all(len(b["callback_data"].encode()) <= 64 for b in buttons)  # batas Telegram
    rows = svc.engine.connect().execute(sa.select(schema.notifications)).all()
    assert {r.kind for r in rows} == {"summary", "recommendation"} and all(r.status == "sent" for r in rows)


def test_notify_not_repeated_for_same_recommendation(run_with_buy, fake, env):
    svc, run = run_with_buy
    tg.notify_run(svc, run, client=fake.client(), env=env)
    run2 = run_market(svc, "NASDAQ", "postclose", tickers=["BRKO"])  # sesi data sama → dedupe
    fake.calls.clear()
    tg.notify_run(svc, run2, client=fake.client(), env=env)
    assert len(fake.calls) == 1  # hanya ringkasan


def test_notify_skipped_when_not_configured(run_with_buy, fake):
    svc, run = run_with_buy
    assert tg.notify_run(svc, run, client=fake.client(), env=tg.TelegramEnv("", "", "")) == 0
    assert fake.calls == []


def test_notify_error_is_recorded_not_raised(run_with_buy, env):
    svc, run = run_with_buy
    bad = tg.TelegramClient("T", transport=httpx.MockTransport(
        lambda r: httpx.Response(403, json={"ok": False, "description": "Forbidden: bot was blocked"})))
    assert tg.notify_run(svc, run, client=bad, env=env) == 0
    rows = svc.engine.connect().execute(sa.select(schema.notifications)).all()
    assert rows and all(r.status == "error" for r in rows) and "blocked" in rows[0].error


# --- tombol ---------------------------------------------------------------------------------------
def callback(data, chat=OWNER, user=OWNER, message_id=55):
    return {"update_id": 1, "callback_query": {"id": "cb1", "data": data, "from": {"id": int(user)},
                                               "message": {"message_id": message_id, "chat": {"id": int(chat)}}}}


def test_approve_button(run_with_buy, fake):
    svc, run = run_with_buy
    rec_id = run.tickers[0].stored_id
    assert tg.handle_update(callback(f"ap:{rec_id}"), ctx(svc, fake)) == "approved"
    assert repo.get_recommendation(svc.engine, rec_id)["status"] == "APPROVED"
    d = svc.engine.connect().execute(sa.select(schema.decisions)).one()
    assert d.channel == "telegram" and d.actor == f"telegram:{OWNER}"
    assert fake.methods() == ["answerCallbackQuery", "editMessageText"]
    assert "APPROVED" in fake.calls[1][1]["text"] and "reply_markup" not in fake.calls[1][1]


def test_second_press_refused(run_with_buy, fake):
    svc, run = run_with_buy
    rec_id = run.tickers[0].stored_id
    c = ctx(svc, fake)
    tg.handle_update(callback(f"rj:{rec_id}"), c)
    assert tg.handle_update(callback(f"ap:{rec_id}"), c) == "refused"
    assert repo.get_recommendation(svc.engine, rec_id)["status"] == "REJECTED"


def test_stranger_cannot_approve(run_with_buy, fake):
    svc, run = run_with_buy
    rec_id = run.tickers[0].stored_id
    assert tg.handle_update(callback(f"ap:{rec_id}", chat="999", user="999"), ctx(svc, fake)) == "ignored"
    assert tg.handle_update(callback(f"ap:{rec_id}", chat=OWNER, user="999"), ctx(svc, fake)) == "ignored"
    assert repo.get_recommendation(svc.engine, rec_id)["status"] == "PENDING"


def test_blocked_cannot_be_approved_via_button(make_svc_factory, fake):
    from tests.test_pipeline import frames
    svc = make_svc_factory(NOW, frames=frames(vix=35))
    run = run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])
    rec_id = run.tickers[0].stored_id
    assert tg.handle_update(callback(f"ap:{rec_id}"), ctx(svc, fake)) == "refused"
    assert "BLOCKED" in fake.calls[0][1]["text"]


# --- perintah --------------------------------------------------------------------------------------
def message(text, chat=OWNER):
    return {"update_id": 2, "message": {"message_id": 1, "chat": {"id": int(chat)}, "text": text}}


def test_commands(run_with_buy, fake):
    svc, run = run_with_buy
    c = ctx(svc, fake)
    assert tg.handle_update(message("/start"), c) == "help"
    assert tg.handle_update(message("/status"), c) == "status"
    status = fake.calls[-1][1]["text"]
    assert "NASDAQ" in status and "PENDING 1" in status
    assert tg.handle_update(message("/watchlist"), c) == "watchlist"
    assert "BBRI.JK" in fake.calls[-1][1]["text"]
    assert tg.handle_update(message("/pending"), c) == "pending"
    assert fake.calls[-1][1]["reply_markup"]["inline_keyboard"]
    assert tg.handle_update(message("/report NASDAQ"), c) == "report"
    assert fake.methods()[-1] == "sendDocument"
    assert tg.handle_update(message("/report XYZ"), c) == "report_bad_market"
    assert tg.handle_update(message("/foo"), c) == "unknown"


def test_commands_from_stranger_ignored(run_with_buy, fake):
    svc, _ = run_with_buy
    assert tg.handle_update(message("/status", chat="999"), ctx(svc, fake)) == "ignored"
    assert fake.calls == []


def test_client_raises_on_api_error():
    c = tg.TelegramClient("T", transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})))
    with pytest.raises(tg.TelegramError, match="chat not found"):
        c.send_message("1", "x")


def test_client_error_does_not_leak_token():
    def boom(request):
        raise httpx.ConnectError("fail", request=request)
    c = tg.TelegramClient("SECRET:TOKEN", transport=httpx.MockTransport(boom))
    with pytest.raises(tg.TelegramError) as ei:
        c.send_message("1", "x")
    assert "SECRET" not in str(ei.value)


def test_format_escapes_html():
    d = {"action": "BUY", "ticker": "A<B", "market": "NYSE", "setup": "x&y", "currency": "USD", "entry": 1,
         "stop_loss": 0.9, "target": 1.3, "quantity": 1, "unit": "share", "max_loss": 0.1, "max_loss_idr": None,
         "reward_risk": 3, "scores": {"total": 70}, "risk_verdict": "PASS", "risk_reasons": [],
         "data_freshness": {"provider": "p", "as_of": "2026-11-27T21:00:00Z", "status": "ok"},
         "status": "PENDING", "id": "r1"}
    t = tg.format_recommendation(d)
    assert "A&lt;B" in t and "x&amp;y" in t and "28-11-2026 04:00 WIB" in t
