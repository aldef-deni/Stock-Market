"""Simulasi eksekusi bersama untuk backtest & paper trading (rule-based, konservatif).

Aturan keluar per bar (setelah entry):
- Bar dibuka di bawah stop (gap turun)  → keluar di OPEN (lebih buruk dari stop) — `stop_gap`
- Bar dibuka di atas target (gap naik)   → keluar di OPEN — `target_gap`
- Low <= stop DAN high >= target di bar sama → `same_bar_rule` (default stop_first, konservatif)
- Low <= stop  → keluar di stop — `stop`
- High >= target → keluar di target — `target`
- Sudah N sesi tanpa kena stop/target → keluar di CLOSE — `timeout`
- Data habis → posisi masih terbuka (None)
Biaya: slippage per sisi (harga eksekusi lebih buruk) + fee beli/jual (% nilai, minimal min_fee).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from aldef.core.config import MarketCosts


@dataclass
class ExitResult:
    index: int | None            # posisi baris di frame bar
    session: date | None
    raw_price: float | None      # harga acuan sebelum slippage
    reason: str | None           # stop | stop_gap | target | target_gap | timeout | None (masih terbuka)
    sessions: int                # jumlah sesi dipegang


def simulate_exit(bars: pd.DataFrame, stop: float, target: float, max_sessions: int, *,
                  same_bar_rule: str = "stop_first", first_is_entry_bar: bool = False) -> ExitResult:
    """`bars` = bar mulai dari sesi pertama posisi dipegang. Jika `first_is_entry_bar`, bar pertama
    adalah bar entry (entry di open) sehingga gap-open tidak berlaku untuk bar itu."""
    n = 0
    for i, (ts, row) in enumerate(bars.iterrows()):
        n += 1
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        sess = pd.Timestamp(ts).date()
        if not (first_is_entry_bar and i == 0):
            if o <= stop:
                return ExitResult(i, sess, o, "stop_gap", n)
            if o >= target:
                return ExitResult(i, sess, o, "target_gap", n)
        hit_stop, hit_target = l <= stop, h >= target
        if hit_stop and hit_target:
            if same_bar_rule == "stop_first":
                return ExitResult(i, sess, stop, "stop", n)
            return ExitResult(i, sess, target, "target", n)
        if hit_stop:
            return ExitResult(i, sess, stop, "stop", n)
        if hit_target:
            return ExitResult(i, sess, target, "target", n)
        if n >= max_sessions:
            return ExitResult(i, sess, c, "timeout", n)
    return ExitResult(None, None, None, None, n)


def buy_fill(price: float, costs: MarketCosts, slippage: bool = True) -> float:
    return price * (1 + costs.slippage_pct / 100) if slippage else price


def sell_fill(price: float, costs: MarketCosts, slippage: bool = True) -> float:
    return price * (1 - costs.slippage_pct / 100) if slippage else price


def fee(value: float, pct: float, min_fee: float) -> float:
    if value <= 0:
        return 0.0
    return max(value * pct / 100, min_fee)


@dataclass
class TradePnL:
    gross: float
    fees: float
    net: float
    r_multiple: float | None
    return_pct: float


def trade_pnl(entry_fill: float, exit_fill: float, shares: int, stop: float, costs: MarketCosts,
              with_fees: bool = True) -> TradePnL:
    """R = laba bersih ÷ risiko awal ((entry − stop) × lembar). Biaya ikut mengurangi R."""
    gross = (exit_fill - entry_fill) * shares
    fees = (fee(entry_fill * shares, costs.buy_fee_pct, costs.min_fee)
            + fee(exit_fill * shares, costs.sell_fee_pct, costs.min_fee)) if with_fees else 0.0
    net = gross - fees
    risk = (entry_fill - stop) * shares
    r = net / risk if risk > 0 else None
    return TradePnL(gross, fees, net, r, 100 * net / (entry_fill * shares))
