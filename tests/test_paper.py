"""Paper trading: APPROVED BUY → posisi simulasi di harga entry; exit stop/target/timeout/SELL."""

import json
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa

from aldef.core import repo, schema
from aldef.evaluation import paper
from aldef.pipeline.runner import run_market

UTC = timezone.utc
T0 = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)   # Senin malam UTC, NYSE sudah close


def frames_with_future(after):
    """Frame pipeline (BRKO breakout per 30 Nov) + bar sesudahnya dari `after(entry_close)`."""
    from tests.test_pipeline import frames
    f = frames()
    df = f["BRKO"]
    close = float(df["close"].iloc[-1])
    rows = after(close)
    from aldef.core.calendars import MarketCalendar
    sessions = MarketCalendar("NYSE", "XNYS").sessions_between(date(2026, 12, 1), date(2027, 3, 31))
    idx = pd.DatetimeIndex(sessions[:len(rows)])
    f["BRKO"] = pd.concat([df, pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=idx)])
    for k in ("^IXIC", "^GSPC", "^VIX", "^TNX"):
        base = f[k]
        last = base.iloc[-1]
        ext = pd.DataFrame([last.values] * len(rows), columns=base.columns, index=idx)
        f[k] = pd.concat([base, ext])
    return f


def approve_buy(make_svc_factory, frames):
    svc = make_svc_factory(T0, frames=frames)
    run = run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])
    t = run.tickers[0]
    assert t.recommendation.status.value == "PENDING"
    repo.decide(svc.engine, t.stored_id, "APPROVED", channel="cli", decided_at=T0 + timedelta(minutes=30))
    return svc, t


def later(make_svc_factory, frames, days):
    return make_svc_factory(T0 + timedelta(days=days), frames=frames)


def test_approved_buy_opens_at_entry_price(make_svc_factory):
    f = frames_with_future(lambda c: [[c, c * 1.005, c * 0.995, c, 1e6]] * 2)
    svc, t = approve_buy(make_svc_factory, f)
    res = paper.sync(svc)
    assert res.opened == ["BRKO"]
    row = paper.trades(svc.engine)[0]
    rec = t.recommendation
    assert row["entry_price"] == pytest.approx(rec.entry)       # tanpa slippage (spesifikasi)
    assert row["shares"] == rec.quantity and row["status"] == "open"
    assert row["fees"] == 0.0                                    # NASDAQ buy_fee 0
    assert paper.sync(svc).opened == []                          # tidak dobel


def test_target_hit_closes_with_positive_r(make_svc_factory):
    def rally(c):
        rows, p = [], c
        for _ in range(12):
            o = p * 1.003
            p *= 1.03
            rows.append([o, p * 1.01, o * 0.998, p, 1e6])
        return rows
    f = frames_with_future(rally)
    svc, t = approve_buy(make_svc_factory, f)
    paper.sync(svc)
    s2 = later(make_svc_factory, f, 20)
    res = paper.sync(s2)
    assert res.closed and res.closed[0][1] in ("target", "target_gap")
    row = paper.trades(s2.engine)[0]
    assert row["status"] == "closed" and row["r_multiple"] > 2.0
    assert row["pnl_idr"] == pytest.approx(row["pnl"] * 16_000)
    assert row["exit_at"] > row["entry_at"]


def test_stop_hit_closes_at_minus_one_r(make_svc_factory):
    f = frames_with_future(lambda c: [[c * 0.99, c * 0.995, c * 0.80, c * 0.85, 1e6]])
    svc, t = approve_buy(make_svc_factory, f)
    paper.sync(svc)
    res = paper.sync(later(make_svc_factory, f, 3))
    row = paper.trades(svc.engine)[0]
    assert res.closed[0][1] == "stop" and row["exit_price"] == pytest.approx(row["stop_loss"])
    assert row["r_multiple"] == pytest.approx(-1.0, abs=0.02)   # sedikit di bawah -1R karena fee jual


def test_timeout(make_svc_factory):
    f = frames_with_future(lambda c: [[c, c * 1.002, c * 0.998, c, 1e6]] * 25)
    svc, _ = approve_buy(make_svc_factory, f)
    paper.sync(svc)
    res = paper.sync(later(make_svc_factory, f, 40))
    assert res.closed[0][1] == "timeout"
    assert paper.trades(svc.engine)[0]["sessions_held"] == svc.cfg.evaluation.paper.max_holding_sessions


def test_approval_during_session_starts_next_session(make_svc_factory):
    """Bar sesi saat keputusan dibuat (open < waktu keputusan) tidak dipakai — tidak ada lookback curang."""
    f = frames_with_future(lambda c: [[c, c * 1.002, c * 0.5, c, 1e6], [c, c * 1.002, c * 0.998, c, 1e6]])
    svc = make_svc_factory(T0, frames=f)
    run = run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])
    # keputusan 1 Des 16:00 UTC = di tengah sesi 1 Des → mulai dihitung dari 2 Des
    repo.decide(svc.engine, run.tickers[0].stored_id, "APPROVED", channel="cli",
                decided_at=datetime(2026, 12, 1, 16, 0, tzinfo=UTC))
    paper.sync(svc)
    paper.sync(later(make_svc_factory, f, 3))
    row = paper.trades(svc.engine)[0]
    assert row["status"] == "open"   # low 50% pada 1 Des diabaikan


def test_sell_approval_closes_position(make_svc_factory):
    f = frames_with_future(lambda c: [[c, c * 1.005, c * 0.995, c * 1.01, 1e6]] * 3)
    svc, t = approve_buy(make_svc_factory, f)
    paper.sync(svc)
    # buat rekomendasi SELL APPROVED untuk BRKO
    from aldef.core.models import Action, DataFreshness, Recommendation, RiskVerdict
    sell = Recommendation(id="sell-brko-1", created_at=T0 + timedelta(days=2), market="NASDAQ", ticker="BRKO",
                          currency="USD", action=Action.SELL, setup="exit_rules", entry=t.recommendation.entry * 1.05,
                          quantity=t.recommendation.quantity, unit="share", risk_verdict=RiskVerdict.PASS,
                          data_freshness=DataFreshness(provider="fake", as_of=T0 + timedelta(days=2)))
    repo.save_recommendation(svc.engine, sell, run_id=None, job="test")
    repo.decide(svc.engine, "sell-brko-1", "APPROVED", channel="cli", decided_at=T0 + timedelta(days=2))
    res = paper.sync(later(make_svc_factory, f, 2))
    assert ("BRKO", "sell_signal") in res.closed
    row = paper.trades(svc.engine)[0]
    assert row["exit_price"] == pytest.approx(t.recommendation.entry * 1.05) and row["r_multiple"] > 0


def test_rejected_and_blocked_not_traded(make_svc_factory):
    from tests.test_pipeline import frames
    svc = make_svc_factory(T0, frames=frames(vix=35))       # BLOCKED
    run_market(svc, "NASDAQ", "premarket", tickers=["BRKO"])
    svc2 = make_svc_factory(T0, frames=frames())
    run = run_market(svc2, "NASDAQ", "postclose", tickers=["BRKO"])
    # rekomendasi kedua mungkin dedupe/berbeda; tolak semua yang PENDING
    for r in repo.list_recommendations(svc2.engine, status="PENDING"):
        repo.decide(svc2.engine, r["id"], "REJECTED", channel="cli", decided_at=T0)
    assert paper.sync(svc2).opened == []


# --- laporan kinerja & hook postclose ---------------------------------------------------------
def test_performance_report(make_svc_factory):
    from aldef.evaluation import report
    f = frames_with_future(lambda c: [[c * 0.99, c * 0.995, c * 0.80, c * 0.85, 1e6]])
    svc, _ = approve_buy(make_svc_factory, f)
    paper.sync(svc)
    s2 = later(make_svc_factory, f, 3)
    paper.sync(s2)
    ctx = report.build(s2.engine, s2.cfg, s2.md)
    assert ctx["overall"]["trades"] == 1 and ctx["per_market"]["NASDAQ"]["metrics"]["win_rate_pct"] == 0.0
    b = ctx["per_market"]["NASDAQ"]["benchmark"]
    assert b["symbol"] == "^IXIC" and b["return_pct"] is not None
    paths = report.write(ctx, s2.cfg)
    md = open(paths[0], encoding="utf-8").read()
    assert paths[0].name.endswith("_ALL_performance.md")
    assert "BRKO" in md and "bukan saran keuangan" in md and "^IXIC" in md


def test_postclose_job_syncs_paper_and_writes_performance(make_svc_factory):
    f = frames_with_future(lambda c: [[c, c * 1.002, c * 0.998, c, 1e6]] * 2)
    svc, _ = approve_buy(make_svc_factory, f)
    s2 = later(make_svc_factory, f, 1)
    run = run_market(s2, "NASDAQ", "postclose", tickers=[])
    assert run.paper is not None and run.paper.opened == ["BRKO"]
    assert any(p.endswith("_ALL_performance.html") for p in run.report_paths)
    assert any(p.endswith("_NASDAQ_postclose.html") for p in run.report_paths)
