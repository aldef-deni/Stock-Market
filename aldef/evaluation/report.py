"""Laporan kinerja: paper trading (APPROVED) + backtest terakhir per setup + benchmark indeks.

File: reports/YYYY-MM-DD_ALL_performance.md/.html (tanggal WIB).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import sqlalchemy as sa

from aldef.core import schema
from aldef.core.calendars import for_market
from aldef.core.timeutil import to_display, utcnow
from aldef.evaluation import paper, performance

MARKETS = ("IDX", "NASDAQ", "NYSE")


def _as_metric_rows(rows: list[dict]) -> list[dict]:
    return [{"r_multiple": r["r_multiple"], "return_pct": r["return_pct"],
             "exit_date": r["exit_at"].date() if r.get("exit_at") else None,
             "sessions": r.get("sessions_held")} for r in rows]


def latest_backtests(engine) -> list[dict]:
    t = schema.backtest_runs
    latest = (sa.select(t.c.market, t.c.setup, sa.func.max(t.c.id).label("mid"))
              .group_by(t.c.market, t.c.setup).subquery())
    stmt = (sa.select(t.c.id, t.c.created_at, t.c.market, t.c.setup, t.c.period_start, t.c.period_end, t.c.tickers,
                      t.c.metrics, t.c.benchmark, t.c.params)
            .join(latest, t.c.id == latest.c.mid).order_by(t.c.market, t.c.setup))
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(stmt)]


def build(engine, cfg, md=None, now: datetime | None = None) -> dict:
    """Konteks laporan. `md` (MarketData) opsional untuk benchmark periode paper trading."""
    now = now or (md.now() if md is not None else utcnow())  # jam yang sama dengan sumber data
    risk_pct = cfg.evaluation.backtest.risk_per_trade_pct
    closed = paper.trades(engine, "closed")
    open_ = paper.trades(engine, "open")
    per_market = {}
    for m in MARKETS:
        c = [r for r in closed if r["market"] == m]
        o = [r for r in open_ if r["market"] == m]
        bench = None
        if md is not None and (c or o):
            start = min(r["entry_at"] for r in c + o).date()
            sym = cfg.settings.markets[m].benchmark
            bars = md.daily(sym, m if sym != "^JKSE" else "IDX", for_market(m, cfg.settings))
            bench = performance.benchmark(bars.df, sym, start, now.date(), bars.provider)
            bench["freshness"] = bars.freshness.value
        per_market[m] = {"metrics": performance.metrics(_as_metric_rows(c), risk_pct), "closed": len(c),
                         "open": len(o), "benchmark": bench}
    for r in open_:  # mark-to-market (belum direalisasi, tanpa biaya jual)
        if r.get("last_price") and r["entry_price"] > r["stop_loss"]:
            r["unrealized_r"] = round((r["last_price"] - r["entry_price"]) / (r["entry_price"] - r["stop_loss"]), 4)
            r["unrealized_pct"] = round((r["last_price"] / r["entry_price"] - 1) * 100, 4)
        else:
            r["unrealized_r"] = r["unrealized_pct"] = None
    return {
        "generated_at": now,
        "overall": performance.metrics(_as_metric_rows(closed), risk_pct),
        "per_market": per_market,
        "closed": closed[:100],
        "open": open_,
        "backtests": latest_backtests(engine),
        "risk_pct": risk_pct,
    }


def write(ctx: dict, cfg) -> list[Path]:
    from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

    from aldef.core.timeutil import fmt_display
    from aldef.reporting.render import DISCLAIMER, TEMPLATES, money, num

    tz = cfg.settings.app.display_timezone
    env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined, trim_blocks=True,
                      lstrip_blocks=True, autoescape=select_autoescape(enabled_extensions=("html.j2",), default=False))
    env.filters.update(money=money, num=num, wib=lambda dt: fmt_display(dt, tz))
    out = cfg.reports_dir
    out.mkdir(parents=True, exist_ok=True)
    d = to_display(ctx["generated_at"], tz).date().isoformat()
    paths = []
    for fmt in ("md", "html"):
        p = out / f"{d}_ALL_performance.{fmt}"
        p.write_text(env.get_template(f"performance.{fmt}.j2").render(**ctx, disclaimer=DISCLAIMER,
                                                                      markets=MARKETS), encoding="utf-8")
        paths.append(p)
    return paths
