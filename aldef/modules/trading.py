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


def _last(s: pd.Series, offset: int = 1) -> float | None:
    if s is None or len(s) < offset:
        return None
    v = s.iloc[-offset]
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def _common(bars: Bars, min_bars: int) -> list[RuleResult]:
    src, as_of = bars.provider, bars.as_of
    return [
        flag("data_fresh", bars.freshness == Freshness.OK, value=bars.freshness.value,
             message=bars.note or "data harian up-to-date", source=src, as_of=as_of),
        check("enough_history", len(bars.df), ">=", min_bars, message="jumlah bar harian",
              source=src, as_of=as_of),
    ]


def _levels(entry: float | None, atr_v: float | None, stop_mult: float, r_mult: float):
    if entry is None or atr_v is None or atr_v <= 0:
        return None, None
    stop = entry - stop_mult * atr_v
    if stop <= 0:
        return None, None
    return stop, entry + r_mult * (entry - stop)


def _breakout(bars: Bars, p: BreakoutVolumeParams, currency: str):
    df = bars.df
    src, as_of = bars.provider, bars.as_of
    need = max(p.breakout_lookback, p.volume_lookback, p.trend_ema, p.rsi_period, p.atr_period,
               p.liquidity_lookback) + 1
    close = df["close"]
    vals = {
        "close": _last(close),
        "prior_high": _last(ind.prior_high(df["high"], p.breakout_lookback)),
        "volume_ratio": _last(ind.relative_volume(df["volume"], p.volume_lookback)),
        f"ema{p.trend_ema}": _last(ind.ema(close, p.trend_ema)),
        "rsi": _last(ind.rsi(close, p.rsi_period)),
        "atr": _last(ind.atr(df, p.atr_period)),
        "avg_value_traded": _last(ind.avg_value_traded(df, p.liquidity_lookback)),
    }
    c = vals["close"]
    rules = _common(bars, need) + [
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


def _pullback(bars: Bars, p: PullbackEmaParams, currency: str):
    df = bars.df
    src, as_of = bars.provider, bars.as_of
    need = max(p.long_ema, p.macd_slow + p.macd_signal, p.atr_period, p.liquidity_lookback) + 1
    close = df["close"]
    m = ind.macd(close, p.macd_fast, p.macd_slow, p.macd_signal)
    vals = {
        "close": _last(close),
        f"ema{p.fast_ema}": _last(ind.ema(close, p.fast_ema)),
        f"ema{p.trend_ema}": _last(ind.ema(close, p.trend_ema)),
        f"ema{p.long_ema}": _last(ind.ema(close, p.long_ema)),
        "rsi": _last(ind.rsi(close, p.rsi_period)),
        "macd_hist": _last(m.hist),
        "macd_hist_prev": _last(m.hist, 2),
        "atr": _last(ind.atr(df, p.atr_period)),
        "avg_value_traded": _last(ind.avg_value_traded(df, p.liquidity_lookback)),
    }
    c, fast, trend, long_ = vals["close"], vals[f"ema{p.fast_ema}"], vals[f"ema{p.trend_ema}"], vals[f"ema{p.long_ema}"]
    dist_atr = None
    if c is not None and fast is not None and vals["atr"]:
        dist_atr = abs(c - fast) / vals["atr"]
    vals["distance_fast_ema_atr"] = dist_atr
    hist_delta = None
    if vals["macd_hist"] is not None and vals["macd_hist_prev"] is not None:
        hist_delta = vals["macd_hist"] - vals["macd_hist_prev"]
    rules = _common(bars, need) + [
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


_EVALUATORS = {"breakout_volume": _breakout, "pullback_ema": _pullback}

# Aturan "gerbang" (kebersihan data & tradability). Wajib lulus; tidak ikut menaikkan skor,
# supaya skor mencerminkan kedekatan dengan setup, bukan sekadar data yang lengkap.
GATE_RULES = frozenset({"data_fresh", "enough_history", "liquidity_min", "atr_available"})


def evaluate_setup(name: str, setup: SetupDef, bars: Bars, currency: str) -> TradeSignal:
    rules, vals, stop, target = _EVALUATORS[setup.type](bars, setup.params, currency)
    gates = [r for r in rules if r.rule in GATE_RULES]
    signal_rules = [r for r in rules if r.rule not in GATE_RULES]
    if not all(r.passed for r in gates) or not signal_rules:
        score = 0.0
    else:
        score = round(100.0 * sum(r.passed for r in signal_rules) / len(signal_rules), 2)
    triggered = all(r.passed for r in rules)
    entry = vals.get("close")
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
