"""Peringatan bearish untuk INVESTOR — rule-based, ambang di config/bearish.yaml.

Bukan sinyal short selling. Tujuannya menjawab: "apakah tren saham ini sedang turun, sehingga
sebaiknya tidak menambah / mempertimbangkan mengurangi posisi?"

Kondisi bearish (aturan bernilai passed=True bila KONDISI BEARISH TERPENUHI):
- bear_death_cross       : EMA50 < EMA200
- bear_below_ema200      : close < EMA200
- bear_ema200_falling    : EMA200 hari ini < EMA200 `slope_lookback` sesi lalu
- bear_lower_high_low    : 2 swing high terakhir turun DAN 2 swing low terakhir turun
- bear_macd_negative     : MACD < signal DAN MACD < 0
- bear_drawdown          : turun ≥ max_drawdown_pct dari puncak 52 minggu
- bear_rsi_weak          : RSI < rsi_weak

Skor = % kondisi aktif di antara kondisi yang datanya tersedia.
Level:
- UNKNOWN : data tidak fresh atau histori < long_ema + slope_lookback (tidak ditebak)
- BEARISH : skor ≥ bearish_min DAN (death cross ATAU close < EMA200) — tren utama wajib turun
- WASPADA : skor ≥ waspada_min
- AMAN    : selain itu
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

from aldef.core.config import BearishConfig
from aldef.core.marketdata import Bars
from aldef.core.models import Freshness, RuleResult, Source
from aldef.core.rules import check, flag
from aldef.modules import indicators as ind

LEVELS = ("UNKNOWN", "AMAN", "WASPADA", "BEARISH")
ADVICE = {
    "BEARISH": "Tren turun terkonfirmasi — hindari beli baru; pemilik posisi pertimbangkan mengurangi / keluar.",
    "WASPADA": "Ada tanda pelemahan — tahan, jangan menambah posisi dulu, pantau stop loss.",
    "AMAN": "Tidak ada tanda tren turun yang dominan.",
    "UNKNOWN": "Data belum cukup / tidak fresh — tidak dinilai.",
}


@dataclass
class BearishAssessment:
    ticker: str
    level: str
    score: float | None
    rules: list[RuleResult]
    values: dict = field(default_factory=dict)
    as_of: datetime | None = None
    source: Source | None = None
    note: str = ""

    @property
    def advice(self) -> str:
        return ADVICE[self.level]

    @property
    def active(self) -> list[RuleResult]:
        return [r for r in self.rules if r.passed]

    @property
    def is_warning(self) -> bool:
        return self.level in ("WASPADA", "BEARISH")


def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def swing_points(df: pd.DataFrame, lookback: int, window: int) -> tuple[list[float], list[float]]:
    """Swing high & swing low terkonfirmasi, URUT WAKTU (bar dengan `window` bar sesudahnya)."""
    d = df.iloc[-lookback:]
    highs, lows = d["high"].to_numpy(dtype=float), d["low"].to_numpy(dtype=float)
    sh, sl = [], []
    for i in range(window, len(d) - window):
        if highs[i] == highs[i - window:i + window + 1].max():
            sh.append(float(highs[i]))
        if lows[i] == lows[i - window:i + window + 1].min():
            sl.append(float(lows[i]))
    # buang swing kembar berurutan (plateau)
    dedupe = lambda xs: [x for j, x in enumerate(xs) if j == 0 or x != xs[j - 1]]  # noqa: E731
    return dedupe(sh), dedupe(sl)


def last_cross(fast: pd.Series, slow: pd.Series) -> tuple[str | None, date | None, int | None]:
    """Persilangan EMA terakhir: ('death'|'golden', tanggal, sesi lalu)."""
    diff = (fast - slow).dropna()
    if len(diff) < 2:
        return None, None, None
    sign = diff.gt(0)
    changed = sign.ne(sign.shift(1))
    changed.iloc[0] = False
    idx = list(changed[changed].index)
    if not idx:
        return None, None, None
    ts = idx[-1]
    kind = "golden" if bool(sign.loc[ts]) else "death"
    ago = len(diff) - 1 - diff.index.get_loc(ts)
    return kind, pd.Timestamp(ts).date(), int(ago)


def assess(bars: Bars | None, cfg: BearishConfig, ticker: str = "") -> BearishAssessment:
    if bars is None or bars.df is None or bars.df.empty:
        return BearishAssessment(ticker, "UNKNOWN", None, [], note="tidak ada data harga")
    df = bars.df
    src, as_of = bars.provider, bars.as_of
    kw = dict(source=src, as_of=as_of)
    close = df["close"]
    fresh = bars.freshness == Freshness.OK
    enough = len(df) >= cfg.min_bars

    ema_f, ema_l = ind.ema(close, cfg.fast_ema), ind.ema(close, cfg.long_ema)
    last = _f(close.iloc[-1])
    ef, el = _f(ema_f.iloc[-1]), _f(ema_l.iloc[-1])
    el_prev = _f(ema_l.iloc[-1 - cfg.slope_lookback]) if len(ema_l) > cfg.slope_lookback else None
    m = ind.macd(close, cfg.macd_fast, cfg.macd_slow, cfg.macd_signal)
    macd_v, sig_v = _f(m.macd.iloc[-1]), _f(m.signal.iloc[-1])
    rsi_v = _f(ind.rsi(close, cfg.rsi_period).iloc[-1])
    window = df.iloc[-cfg.drawdown_lookback:]
    peak = _f(window["high"].max())
    dd = round((1 - last / peak) * 100, 4) if (peak and last is not None) else None
    sh, sl = swing_points(df, cfg.swing_lookback, cfg.swing_window)
    structure = None
    if len(sh) >= 2 and len(sl) >= 2:
        structure = sh[-1] < sh[-2] and sl[-1] < sl[-2]
    kind, cross_date, cross_ago = last_cross(ema_f, ema_l)

    rules = [
        check("bear_death_cross", ef, "<", el, message=f"EMA{cfg.fast_ema} di bawah EMA{cfg.long_ema} (death cross)", **kw),
        check("bear_below_ema200", last, "<", el, message=f"harga penutupan di bawah EMA{cfg.long_ema}", **kw),
        check("bear_ema200_falling", el, "<", el_prev,
              message=f"EMA{cfg.long_ema} menurun dibanding {cfg.slope_lookback} sesi lalu", **kw),
        (flag("bear_lower_high_low", structure, value=[round(x, 4) for x in (sh[-2:] + sl[-2:])],
              message="2 swing high & 2 swing low terakhir sama-sama turun (lower high, lower low)", **kw)
         if structure is not None else
         check("bear_lower_high_low", None, "is", True, message="swing high/low belum cukup — tidak dihitung", **kw)),
        (flag("bear_macd_negative", macd_v < sig_v and macd_v < 0, value=round(macd_v - sig_v, 6),
              message="MACD di bawah signal dan di bawah nol (momentum turun)", **kw)
         if macd_v is not None and sig_v is not None else
         check("bear_macd_negative", None, "is", True, message="MACD belum bisa dihitung — tidak dihitung", **kw)),
        check("bear_drawdown", dd, ">=", cfg.max_drawdown_pct, message="turun dari puncak 52 minggu (%)", **kw),
        check("bear_rsi_weak", rsi_v, "<", cfg.rsi_weak, message=f"RSI{cfg.rsi_period} lemah", **kw),
    ]
    for r in rules:  # aturan tanpa data: pesan sudah menjelaskan; buang akhiran generik check()
        if r.value is None:
            r.message = r.message.replace(" [data missing/stale]", "")
    values = {"close": last, "ema_fast": ef, "ema_long": el, "ema_long_prev": el_prev, "macd": macd_v,
              "macd_signal": sig_v, "rsi": rsi_v, "peak_52w": peak, "drawdown_pct": dd,
              "cross": kind, "cross_date": cross_date.isoformat() if cross_date else None, "cross_ago": cross_ago,
              "cross_recent": cross_ago is not None and cross_ago <= cfg.cross_recent_sessions,
              "bars": len(df), "min_bars": cfg.min_bars}

    if not fresh or not enough:
        note = (f"data {bars.freshness.value}" if not fresh
                else f"histori {len(df)} sesi < {cfg.min_bars} sesi yang dibutuhkan")
        return BearishAssessment(ticker, "UNKNOWN", None, rules, values, as_of, bars.source, note)
    scored = [r for r in rules if r.value is not None]
    score = round(100.0 * sum(r.passed for r in scored) / len(scored), 2) if scored else None
    primary = any(r.passed for r in rules if r.rule in ("bear_death_cross", "bear_below_ema200"))
    if score is None:
        level = "UNKNOWN"
    elif score >= cfg.levels.bearish_min and primary:
        level = "BEARISH"
    elif score >= cfg.levels.waspada_min:
        level = "WASPADA"
    else:
        level = "AMAN"
    return BearishAssessment(ticker, level, score, rules, values, as_of, bars.source)
