"""Modul trading: evaluasi setup teknikal berbasis aturan.

Setiap setup menghasilkan daftar RuleResult (nilai aktual vs ambang). Setup "triggered"
hanya jika SEMUA aturan lulus, termasuk `data_fresh` — data stale/missing tidak pernah
memicu sinyal. Skor trading (0–100) = persentase aturan SINYAL yang lulus; jika ada aturan
gerbang (data/likuiditas/ATR) yang gagal, skor = 0.

Entry referensi = close sesi terakhir yang sudah close (sinyal dievaluasi setelah close).
Level harga mentah; pembulatan ke fraksi harga (tick) dilakukan modul risk.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from aldef.core.config import BreakoutVolumeParams, PullbackEmaParams, SetupDef
from aldef.core.marketdata import Bars
from aldef.core.models import Freshness, RuleResult, Source
from aldef.core.rules import check, flag
from aldef.modules import indicators as ind


@dataclass
class TradeSignal:
    ticker: str
    market: str
    currency: str
    setup: str
    setup_type: str
    triggered: bool
    score: float
    rules: list[RuleResult]
    entry: float | None
    stop_loss: float | None
    target: float | None
    indicators: dict[str, float | None] = field(default_factory=dict)
    as_of: datetime | None = None
    source: Source | None = None

    @property
    def rules_passed(self) -> list[RuleResult]:
        return [r for r in self.rules if r.passed]

    @property
    def rules_failed(self) -> list[RuleResult]:
        return [r for r in self.rules if not r.passed]


@dataclass
class RowContext:
    """Konteks evaluasi satu bar: jumlah bar s/d bar itu, status data, sumber & waktu."""
    n_bars: int
    fresh: bool = True
    freshness_value: str = "ok"
    note: str = ""
    source: str | None = None
    as_of: datetime | None = None


def _common(ctx: RowContext, min_bars: int) -> list[RuleResult]:
    src, as_of = ctx.source, ctx.as_of
    return [
        flag("data_fresh", ctx.fresh, value=ctx.freshness_value,
             message=ctx.note or "data harian up-to-date", source=src, as_of=as_of),
        check("enough_history", ctx.n_bars, ">=", min_bars, message="jumlah bar harian",
              source=src, as_of=as_of),
    ]


def _levels(entry: float | None, atr_v: float | None, stop_mult: float, r_mult: float):
    if entry is None or atr_v is None or atr_v <= 0:
        return None, None
    stop = entry - stop_mult * atr_v
    if stop <= 0:
        return None, None
    return stop, entry + r_mult * (entry - stop)


# --- breakout_volume ---------------------------------------------------------------------
def _breakout_need(p: BreakoutVolumeParams) -> int:
    return max(p.breakout_lookback, p.volume_lookback, p.trend_ema, p.rsi_period, p.atr_period,
               p.liquidity_lookback) + 1


def _breakout_series(df: pd.DataFrame, p: BreakoutVolumeParams) -> dict[str, pd.Series]:
    close = df["close"]
    return {
        "close": close,
        "prior_high": ind.prior_high(df["high"], p.breakout_lookback),
        "volume_ratio": ind.relative_volume(df["volume"], p.volume_lookback),
        f"ema{p.trend_ema}": ind.ema(close, p.trend_ema),
        "rsi": ind.rsi(close, p.rsi_period),
        "atr": ind.atr(df, p.atr_period),
        "avg_value_traded": ind.avg_value_traded(df, p.liquidity_lookback),
    }


def _breakout_rules(vals: dict, ctx: RowContext, p: BreakoutVolumeParams, currency: str):
    src, as_of = ctx.source, ctx.as_of
    c = vals["close"]
    rules = _common(ctx, _breakout_need(p)) + [
        check("close_above_prior_high", c, ">", vals["prior_high"],
              message=f"close > high tertinggi {p.breakout_lookback} bar sebelumnya", source=src, as_of=as_of),
        check("volume_ratio_min", vals["volume_ratio"], ">=", p.min_volume_ratio,
              message=f"volume / rata-rata {p.volume_lookback} hari", source=src, as_of=as_of),
        check("close_above_trend_ema", c, ">", vals[f"ema{p.trend_ema}"],
              message=f"close > EMA{p.trend_ema}", source=src, as_of=as_of),
        check("rsi_max", vals["rsi"], "<=", p.rsi_max, message=f"RSI{p.rsi_period}", source=src, as_of=as_of),
        check("liquidity_min", vals["avg_value_traded"], ">=", p.min_avg_value_traded.for_currency(currency),
              message=f"rata-rata nilai transaksi {p.liquidity_lookback} hari ({currency})",
              source=src, as_of=as_of),
        check("atr_available", vals["atr"], ">", 0, message=f"ATR{p.atr_period}", source=src, as_of=as_of),
    ]
    stop, target = _levels(c, vals["atr"], p.stop_atr_mult, p.target_r_multiple)
    return rules, vals, stop, target


# --- pullback_ema --------------------------------------------------------------------------
def _pullback_need(p: PullbackEmaParams) -> int:
    return max(p.long_ema, p.macd_slow + p.macd_signal, p.atr_period, p.liquidity_lookback) + 1


def _pullback_series(df: pd.DataFrame, p: PullbackEmaParams) -> dict[str, pd.Series]:
    close = df["close"]
    m = ind.macd(close, p.macd_fast, p.macd_slow, p.macd_signal)
    return {
        "close": close,
        f"ema{p.fast_ema}": ind.ema(close, p.fast_ema),
        f"ema{p.trend_ema}": ind.ema(close, p.trend_ema),
        f"ema{p.long_ema}": ind.ema(close, p.long_ema),
        "rsi": ind.rsi(close, p.rsi_period),
        "macd_hist": m.hist,
        "macd_hist_prev": m.hist.shift(1),
        "atr": ind.atr(df, p.atr_period),
        "avg_value_traded": ind.avg_value_traded(df, p.liquidity_lookback),
    }


def _pullback_rules(vals: dict, ctx: RowContext, p: PullbackEmaParams, currency: str):
    src, as_of = ctx.source, ctx.as_of
    vals = dict(vals)
    c, fast, trend, long_ = vals["close"], vals[f"ema{p.fast_ema}"], vals[f"ema{p.trend_ema}"], vals[f"ema{p.long_ema}"]
    dist_atr = None
    if c is not None and fast is not None and vals["atr"]:
        dist_atr = abs(c - fast) / vals["atr"]
    vals["distance_fast_ema_atr"] = dist_atr
    hist_delta = None
    if vals["macd_hist"] is not None and vals["macd_hist_prev"] is not None:
        hist_delta = vals["macd_hist"] - vals["macd_hist_prev"]
    rules = _common(ctx, _pullback_need(p)) + [
        check("trend_up", trend, ">", long_,
              message=f"EMA{p.trend_ema} > EMA{p.long_ema}", source=src, as_of=as_of),
        check("close_above_trend_ema", c, ">", trend,
              message=f"close > EMA{p.trend_ema}", source=src, as_of=as_of),
        check("near_fast_ema", dist_atr, "<=", p.max_distance_atr,
              message=f"|close - EMA{p.fast_ema}| dalam satuan ATR", source=src, as_of=as_of),
        check("rsi_range", vals["rsi"], "between", (p.rsi_min, p.rsi_max),
              message=f"RSI{p.rsi_period}", source=src, as_of=as_of),
        check("macd_hist_rising", hist_delta, ">", 0, message="histogram MACD naik vs kemarin",
              source=src, as_of=as_of),
        check("liquidity_min", vals["avg_value_traded"], ">=", p.min_avg_value_traded.for_currency(currency),
              message=f"rata-rata nilai transaksi {p.liquidity_lookback} hari ({currency})",
              source=src, as_of=as_of),
        check("atr_available", vals["atr"], ">", 0, message=f"ATR{p.atr_period}", source=src, as_of=as_of),
    ]
    stop, target = _levels(c, vals["atr"], p.stop_atr_mult, p.target_r_multiple)
    return rules, vals, stop, target


_NEED = {"breakout_volume": _breakout_need, "pullback_ema": _pullback_need}


def min_bars(setup: SetupDef) -> int:
    """Jumlah bar minimum agar aturan `enough_history` lulus."""
    return _NEED[setup.type](setup.params)


_SERIES = {"breakout_volume": _breakout_series, "pullback_ema": _pullback_series}
_RULES = {"breakout_volume": _breakout_rules, "pullback_ema": _pullback_rules}

# Aturan "gerbang" (kebersihan data & tradability). Wajib lulus; tidak ikut menaikkan skor,
# supaya skor mencerminkan kedekatan dengan setup, bukan sekadar data yang lengkap.
GATE_RULES = frozenset({"data_fresh", "enough_history", "liquidity_min", "atr_available"})


def indicator_frame(setup: SetupDef, df: pd.DataFrame) -> pd.DataFrame:
    """Semua indikator setup untuk SELURUH histori (kausal: nilai di bar t hanya memakai data <= t).
    Dipakai sinyal live (bar terakhir) dan backtest (setiap bar) — satu sumber logika."""
    return pd.DataFrame(_SERIES[setup.type](df, setup.params), index=df.index)


def row_values(frame: pd.DataFrame, i: int) -> dict[str, float | None]:
    if frame.empty:
        return {c: None for c in frame.columns}
    row = frame.iloc[i]
    return {k: (None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v))
            for k, v in row.items()}


def evaluate_row(name: str, setup: SetupDef, vals: dict, ctx: RowContext, currency: str):
    """Evaluasi aturan setup pada satu bar → (rules, vals, triggered, score, entry, stop, target)."""
    rules, vals, stop, target = _RULES[setup.type](vals, ctx, setup.params, currency)
    gates = [r for r in rules if r.rule in GATE_RULES]
    signal_rules = [r for r in rules if r.rule not in GATE_RULES]
    if not all(r.passed for r in gates) or not signal_rules:
        score = 0.0
    else:
        score = round(100.0 * sum(r.passed for r in signal_rules) / len(signal_rules), 2)
    triggered = all(r.passed for r in rules)
    return rules, vals, triggered, score, vals.get("close"), stop, target


def evaluate_setup(name: str, setup: SetupDef, bars: Bars, currency: str) -> TradeSignal:
    frame = indicator_frame(setup, bars.df)
    vals = row_values(frame, -1)
    ctx = RowContext(n_bars=len(bars.df), fresh=bars.freshness == Freshness.OK,
                     freshness_value=bars.freshness.value, note=bars.note, source=bars.provider,
                     as_of=bars.as_of)
    rules, vals, triggered, score, entry, stop, target = evaluate_row(name, setup, vals, ctx, currency)
    return TradeSignal(
        ticker=bars.ticker, market=bars.market, currency=currency, setup=name, setup_type=setup.type,
        triggered=triggered, score=score, rules=rules,
        entry=entry, stop_loss=stop, target=target,
        indicators={k: (round(v, 6) if isinstance(v, float) else v) for k, v in vals.items()},
        as_of=bars.as_of, source=bars.source,
    )


def evaluate(bars: Bars, currency: str, setups: dict[str, SetupDef]) -> list[TradeSignal]:
    return [evaluate_setup(name, s, bars, currency) for name, s in setups.items()]


def best_signal(signals: list[TradeSignal]) -> TradeSignal | None:
    """Prioritas: setup triggered dengan skor tertinggi; jika tidak ada, skor tertinggi."""
    if not signals:
        return None
    return sorted(signals, key=lambda s: (s.triggered, s.score), reverse=True)[0]
