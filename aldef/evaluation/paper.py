"""Paper trading otomatis: rekomendasi BUY yang APPROVED dicatat seolah dieksekusi di harga entry.

Alur `sync()` (dipanggil job postclose & `aldef paper sync`):
1. BUY APPROVED tanpa paper trade → buka posisi: entry = harga entry rekomendasi, waktu = saat
   keputusan, jumlah = quantity rekomendasi (lot × 100 untuk IDX), fee beli dari config.
2. SELL APPROVED untuk ticker yang punya posisi terbuka (dibuka sebelum keputusan) → tutup di harga
   entry rekomendasi SELL (`sell_signal`).
3. Posisi terbuka lain dievaluasi dengan aturan exit yang SAMA dengan backtest (stop/target/gap/
   timeout) memakai bar harian setelah entry (sesi yang open-nya ≥ waktu keputusan).
Tidak ada order ke broker. Data stale/missing → posisi tidak diubah (dicatat di event log).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd
import sqlalchemy as sa

from aldef.core import schema
from aldef.core.calendars import for_market
from aldef.core.fx import FxUnavailable, convert
from aldef.core.models import Freshness
from aldef.evaluation.simulate import buy_fill, fee, sell_fill, simulate_exit, trade_pnl


@dataclass
class SyncResult:
    opened: list[str] = field(default_factory=list)
    closed: list[tuple[str, str]] = field(default_factory=list)   # (ticker, reason)
    still_open: int = 0
    skipped: list[str] = field(default_factory=list)


def _shares(quantity: int, unit: str, lot_size: int) -> int:
    return quantity * lot_size if unit == "lot" else quantity


def open_approved(svc, now: datetime, res: SyncResult) -> None:
    cfg = svc.cfg
    r, d, p = schema.recommendations, schema.decisions, schema.paper_trades
    stmt = (sa.select(r, d.c.decided_at).join(d, d.c.recommendation_id == r.c.id)
            .outerjoin(p, p.c.recommendation_id == r.c.id)
            .where(r.c.status == "APPROVED", r.c.action == "BUY", p.c.id.is_(None))
            .order_by(d.c.decided_at))
    with svc.engine.connect() as conn:
        rows = [dict(x._mapping) for x in conn.execute(stmt)]
    pc = cfg.evaluation.paper
    for row in rows:
        if not row["entry"] or not row["stop_loss"] or not row["target"] or row["quantity"] < 1:
            res.skipped.append(f"{row['ticker']}: level/jumlah tidak lengkap")
            continue
        costs = cfg.evaluation.costs[row["market"]]
        shares = _shares(row["quantity"], row["unit"], cfg.risk.markets[row["market"]].lot_size)
        entry = buy_fill(row["entry"], costs, pc.apply_slippage)
        buy_fee = fee(entry * shares, costs.buy_fee_pct, costs.min_fee) if pc.apply_fees else 0.0
        with svc.engine.begin() as conn:
            conn.execute(p.insert().values(
                recommendation_id=row["id"], market=row["market"], ticker=row["ticker"], currency=row["currency"],
                setup=row["setup"], unit=row["unit"], quantity=row["quantity"], shares=shares,
                entry_at=row["decided_at"], entry_price=entry, stop_loss=row["stop_loss"], target=row["target"],
                fees=buy_fee, status="open", updated_at=now))
        res.opened.append(row["ticker"])
        svc.events.log("paper_opened", ticker=row["ticker"], rec_id=row["id"], entry=entry, shares=shares)


def _close(svc, trade: dict, *, exit_at: datetime, raw_price: float, reason: str, sessions: int | None,
           usdidr, now: datetime) -> None:
    cfg = svc.cfg
    pc = cfg.evaluation.paper
    costs = cfg.evaluation.costs[trade["market"]]
    exit_price = sell_fill(raw_price, costs, pc.apply_slippage)
    pnl = trade_pnl(trade["entry_price"], exit_price, trade["shares"], trade["stop_loss"], costs, pc.apply_fees)
    try:
        pnl_idr = round(convert(pnl.net, trade["currency"], "IDR", usdidr), 2)
    except FxUnavailable:
        pnl_idr = None
    p = schema.paper_trades
    with svc.engine.begin() as conn:
        conn.execute(p.update().where(p.c.id == trade["id"]).values(
            exit_at=exit_at, exit_price=exit_price, exit_reason=reason, sessions_held=sessions, fees=pnl.fees,
            pnl=round(pnl.net, 6), pnl_idr=pnl_idr, r_multiple=round(pnl.r_multiple, 6) if pnl.r_multiple else None,
            return_pct=round(pnl.return_pct, 6), last_price=raw_price, last_price_at=exit_at, status="closed",
            updated_at=now))
    svc.events.log("paper_closed", ticker=trade["ticker"], reason=reason, r=pnl.r_multiple, pnl=pnl.net)


def close_on_sell(svc, now: datetime, res: SyncResult, usdidr) -> None:
    r, d, p = schema.recommendations, schema.decisions, schema.paper_trades
    stmt = (sa.select(r.c.ticker, r.c.entry, d.c.decided_at).join(d, d.c.recommendation_id == r.c.id)
            .where(r.c.status == "APPROVED", r.c.action == "SELL").order_by(d.c.decided_at))
    with svc.engine.connect() as conn:
        sells = [dict(x._mapping) for x in conn.execute(stmt)]
        open_ = [dict(x._mapping) for x in conn.execute(sa.select(p).where(p.c.status == "open"))]
    for s in sells:
        for t in open_:
            if t["ticker"] == s["ticker"] and t["entry_at"] < s["decided_at"] and t["status"] == "open" and s["entry"]:
                _close(svc, t, exit_at=s["decided_at"], raw_price=s["entry"], reason="sell_signal", sessions=None,
                       usdidr=usdidr, now=now)
                t["status"] = "closed"
                res.closed.append((t["ticker"], "sell_signal"))


def update_open(svc, now: datetime, res: SyncResult, usdidr) -> None:
    cfg = svc.cfg
    p = schema.paper_trades
    with svc.engine.connect() as conn:
        open_ = [dict(x._mapping) for x in conn.execute(sa.select(p).where(p.c.status == "open"))]
    for t in open_:
        cal = for_market(t["market"], cfg.settings)
        bars = svc.md.daily(t["ticker"], t["market"], cal)
        if bars.df.empty:  # missing: tidak ada yang bisa dinilai
            res.skipped.append(f"{t['ticker']}: data {bars.freshness.value}")
            svc.events.log("paper_skipped", "WARNING", ticker=t["ticker"], freshness=bars.freshness.value)
            res.still_open += 1
            continue
        # Bar yang SUDAH ada tetap dinilai walau data terbaru stale: stop/target yang tersentuh di
        # bar-bar itu adalah fakta. Bila tidak ada exit & data stale → tetap terbuka + dicatat.
        df = bars.df
        # Hanya sesi bursa yang open-nya ≥ waktu keputusan (bar di luar kalender bursa diabaikan).
        mask = [cal.is_session(ts.date()) and cal.session_times(ts.date()).open_utc >= t["entry_at"]
                for ts in df.index]
        hold = df[pd.Series(mask, index=df.index)]
        ex = simulate_exit(hold, t["stop_loss"], t["target"], cfg.evaluation.paper.max_holding_sessions,
                           same_bar_rule=cfg.evaluation.backtest.same_bar_rule)
        if ex.reason is not None:
            exit_at = cal.session_times(ex.session).close_utc
            _close(svc, t, exit_at=exit_at, raw_price=ex.raw_price, reason=ex.reason, sessions=ex.sessions,
                   usdidr=usdidr, now=now)
            res.closed.append((t["ticker"], ex.reason))
            continue
        with svc.engine.begin() as conn:
            conn.execute(p.update().where(p.c.id == t["id"]).values(
                last_price=float(df["close"].iloc[-1]), last_price_at=bars.as_of, sessions_held=ex.sessions,
                updated_at=now))
        if bars.freshness != Freshness.OK:
            res.skipped.append(f"{t['ticker']}: data {bars.freshness.value} (posisi tetap terbuka)")
            svc.events.log("paper_stale", "WARNING", ticker=t["ticker"], freshness=bars.freshness.value)
        res.still_open += 1


def sync(svc) -> SyncResult:
    if svc.engine is None:
        raise RuntimeError("Paper trading membutuhkan database")
    now = svc.now_fn()
    res = SyncResult()
    usdidr = svc.md.usdidr()
    open_approved(svc, now, res)
    close_on_sell(svc, now, res, usdidr)
    update_open(svc, now, res, usdidr)
    svc.events.log("paper_sync", opened=len(res.opened), closed=len(res.closed), still_open=res.still_open,
                   skipped=res.skipped)
    return res


def trades(engine, status: str | None = None) -> list[dict]:
    p = schema.paper_trades
    stmt = sa.select(p).order_by(p.c.entry_at.desc())
    if status:
        stmt = stmt.where(p.c.status == status)
    with engine.connect() as conn:
        return [dict(x._mapping) for x in conn.execute(stmt)]
