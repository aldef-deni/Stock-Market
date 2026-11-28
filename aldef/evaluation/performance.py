"""Metrik kinerja: win rate, rata-rata R, expectancy, profit factor, max drawdown, vs benchmark."""

from __future__ import annotations

from datetime import date

import pandas as pd


def _r(x) -> float | None:
    return None if x is None else round(float(x), 4)


def metrics(trades: list[dict], risk_per_trade_pct: float = 1.0) -> dict:
    """`trades`: dict dengan kunci r_multiple, return_pct, exit_date (date), sessions.
    Kurva ekuitas: setiap trade mempertaruhkan `risk_per_trade_pct`% ekuitas (dimajemukkan),
    diurutkan menurut tanggal keluar."""
    closed = [t for t in trades if t.get("r_multiple") is not None]
    n = len(closed)
    if n == 0:
        return {"trades": 0, "win_rate_pct": None, "avg_r": None, "expectancy_r": None,
                "expectancy_pct": None, "profit_factor": None, "avg_win_r": None, "avg_loss_r": None,
                "best_r": None, "worst_r": None, "max_drawdown_r": None, "max_drawdown_pct": None,
                "total_return_pct": None, "avg_sessions": None}
    rs = [float(t["r_multiple"]) for t in closed]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    ordered = sorted(closed, key=lambda t: (t.get("exit_date") or date.max))
    cum_r = peak_r = 0.0
    dd_r = 0.0
    equity = peak_eq = 1.0
    dd_pct = 0.0
    for t in ordered:
        r = float(t["r_multiple"])
        cum_r += r
        peak_r = max(peak_r, cum_r)
        dd_r = max(dd_r, peak_r - cum_r)
        equity *= 1 + risk_per_trade_pct / 100 * r
        peak_eq = max(peak_eq, equity)
        dd_pct = max(dd_pct, (peak_eq - equity) / peak_eq * 100)
    sessions = [t["sessions"] for t in closed if t.get("sessions")]
    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": _r(100 * len(wins) / n),
        "avg_r": _r(sum(rs) / n),
        "expectancy_r": _r(sum(rs) / n),
        "expectancy_pct": _r(sum(float(t["return_pct"]) for t in closed) / n),
        "profit_factor": _r(gross_win / gross_loss) if gross_loss > 0 else None,
        "avg_win_r": _r(sum(wins) / len(wins)) if wins else None,
        "avg_loss_r": _r(sum(losses) / len(losses)) if losses else None,
        "best_r": _r(max(rs)),
        "worst_r": _r(min(rs)),
        "total_r": _r(sum(rs)),
        "max_drawdown_r": _r(dd_r),
        "max_drawdown_pct": _r(dd_pct),
        "total_return_pct": _r((equity - 1) * 100),
        "avg_sessions": _r(sum(sessions) / len(sessions)) if sessions else None,
        "risk_per_trade_pct": risk_per_trade_pct,
    }


def benchmark(df: pd.DataFrame | None, symbol: str, start: date, end: date, provider: str) -> dict:
    """Buy & hold indeks acuan pada periode yang sama (close ke close)."""
    out = {"symbol": symbol, "provider": provider, "start": start.isoformat(), "end": end.isoformat(),
           "return_pct": None, "max_drawdown_pct": None, "note": ""}
    if df is None or df.empty:
        out["note"] = "data benchmark tidak tersedia"
        return out
    s = df["close"][(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))].dropna()
    if len(s) < 2:
        out["note"] = "data benchmark tidak cukup untuk periode ini"
        return out
    peak = s.cummax()
    out.update(start_close=float(s.iloc[0]), end_close=float(s.iloc[-1]),
               first_session=s.index[0].date().isoformat(), last_session=s.index[-1].date().isoformat(),
               return_pct=_r((s.iloc[-1] / s.iloc[0] - 1) * 100),
               max_drawdown_pct=_r(float(((peak - s) / peak).max() * 100)))
    return out
