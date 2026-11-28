"""Modul market: regime risk-on / neutral / risk-off per pasar.

Aturan (ambang di config/market.yaml):
- Per indeks: close > MA50, close > MA200, MA50 > MA200
- VIX <= caution_above (dan VIX >= risk_off_above memaksa RISK_OFF)
- US 10Y: kenaikan yield dalam N sesi <= max_rise_bps (pasar AS)
- USD/IDR: kenaikan kurs dalam N bar <= max_rise_pct (pasar IDX)

Skor = % aturan lulus. Jika data indeks UTAMA tidak fresh → regime UNKNOWN
(tidak ditebak); modul risk bisa memblokir sinyal pada UNKNOWN.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

import pandas as pd

from aldef.core.config import MarketConfig
from aldef.core.marketdata import Bars
from aldef.core.models import DataPoint, Freshness, RuleResult, Source
from aldef.core.rules import check
from aldef.modules import indicators as ind


class Regime(StrEnum):
    RISK_ON = "RISK_ON"
    NEUTRAL = "NEUTRAL"
    RISK_OFF = "RISK_OFF"
    UNKNOWN = "UNKNOWN"


@dataclass
class MarketRegime:
    market: str
    regime: Regime
    score: float
    rules: list[RuleResult]
    as_of: datetime | None
    sources: list[Source] = field(default_factory=list)
    values: dict[str, float | None] = field(default_factory=dict)
    reason: str = ""

    @property
    def rules_passed(self):
        return [r for r in self.rules if r.passed]

    @property
    def rules_failed(self):
        return [r for r in self.rules if not r.passed]


def _last(s: pd.Series) -> float | None:
    s = s.dropna()
    return float(s.iloc[-1]) if len(s) else None


def _fresh_value(v, bars: Bars):
    return v if bars.freshness == Freshness.OK else None


def _index_rules(sym: str, bars: Bars, ma_fast: int, ma_slow: int, values: dict) -> list[RuleResult]:
    close = bars.df["close"] if not bars.df.empty else pd.Series(dtype=float)
    c = _last(close)
    f = _last(ind.sma(close, ma_fast))
    s = _last(ind.sma(close, ma_slow))
    values.update({f"{sym}.close": c, f"{sym}.ma{ma_fast}": f, f"{sym}.ma{ma_slow}": s})
    note = "" if bars.freshness == Freshness.OK else f"(data {bars.freshness.value})"
    kw = dict(source=bars.provider, as_of=bars.as_of)
    return [
        check(f"{sym}_above_ma{ma_fast}", _fresh_value(c, bars), ">", f, message=f"{sym} close > MA{ma_fast} {note}".strip(), **kw),
        check(f"{sym}_above_ma{ma_slow}", _fresh_value(c, bars), ">", s, message=f"{sym} close > MA{ma_slow} {note}".strip(), **kw),
        check(f"{sym}_ma{ma_fast}_above_ma{ma_slow}", _fresh_value(f, bars), ">", s,
              message=f"{sym} MA{ma_fast} > MA{ma_slow} {note}".strip(), **kw),
    ]


def assess_regime(
    market: str,
    cfg: MarketConfig,
    bars: dict[str, Bars],
    usdidr_hist: tuple[pd.Series, DataPoint] | None = None,
    macro: tuple[list[RuleResult], dict, list[Source]] | None = None,
) -> MarketRegime:
    """Fungsi murni: data masuk → regime + daftar aturan. `bars` berisi indeks, VIX, TNX."""
    mdef = cfg.markets[market]
    rules: list[RuleResult] = []
    values: dict[str, float | None] = {}
    sources: list[Source] = []
    as_ofs: list[datetime] = []

    def use(b: Bars):
        sources.append(Source(provider=b.provider, as_of=b.as_of, note=f"{b.ticker}: {b.freshness.value}"))
        if b.as_of:
            as_ofs.append(b.as_of)

    primary = mdef.indices[0]
    for sym in mdef.indices:
        b = bars.get(sym)
        if b is None:
            rules.append(check(f"{sym}_data", None, ">", 0, message=f"data {sym} tidak diambil"))
            continue
        use(b)
        rules.extend(_index_rules(sym, b, cfg.ma_fast, cfg.ma_slow, values))

    vix_forced_off = False
    if mdef.use_vix:
        b = bars.get(cfg.vix.symbol)
        vix = _fresh_value(b.last().value, b) if b else None
        if b:
            use(b)
        values["vix"] = vix
        kw = dict(source=b.provider if b else None, as_of=b.as_of if b else None)
        rules.append(check("vix_calm", vix, "<=", cfg.vix.caution_above, message="VIX", **kw))
        rules.append(check("vix_below_risk_off", vix, "<", cfg.vix.risk_off_above, message="VIX ambang risk-off", **kw))
        vix_forced_off = vix is not None and vix >= cfg.vix.risk_off_above

    if mdef.use_us10y:
        b = bars.get(cfg.us10y.symbol)
        change_bps = None
        if b:
            use(b)
            close = b.df["close"]
            if b.freshness == Freshness.OK and len(close) > cfg.us10y.lookback:
                change_bps = (float(close.iloc[-1]) - float(close.iloc[-1 - cfg.us10y.lookback])) * 100
            values["us10y"] = _last(close) if len(close) else None
        values["us10y_change_bps"] = change_bps
        rules.append(check("us10y_rise_limited", change_bps, "<=", cfg.us10y.max_rise_bps,
                           message=f"perubahan yield 10Y {cfg.us10y.lookback} sesi (bps)",
                           source=b.provider if b else None, as_of=b.as_of if b else None))

    if mdef.use_usdidr:
        change_pct = None
        src = as_of = None
        if usdidr_hist is not None:
            s, dp = usdidr_hist
            src, as_of = dp.source.provider, dp.source.as_of
            sources.append(dp.source)
            if dp.usable and len(s) > cfg.usdidr.lookback:
                change_pct = (float(s.iloc[-1]) / float(s.iloc[-1 - cfg.usdidr.lookback]) - 1) * 100
            values["usdidr"] = dp.value
        values["usdidr_change_pct"] = change_pct
        rules.append(check("usdidr_rise_limited", change_pct, "<=", cfg.usdidr.max_rise_pct,
                           message=f"pelemahan rupiah {cfg.usdidr.lookback} bar (%)", source=src, as_of=as_of))

    if macro is not None:  # aturan makro (FRED / BI) — tanpa data: dicatat, tidak dihitung
        m_rules, m_values, m_sources = macro
        rules.extend(m_rules)
        values.update({f"macro.{k}": v for k, v in m_values.items()})
        sources.extend(m_sources)
    from aldef.modules.macro import is_unscored

    scored = [r for r in rules if not is_unscored(r)]
    passed = sum(r.passed for r in scored)
    score = round(100.0 * passed / len(scored), 2) if scored else 0.0
    pb = bars.get(primary)
    as_of = min(as_ofs) if as_ofs else None

    if pb is None or pb.freshness != Freshness.OK or pb.df.empty:
        regime, reason = Regime.UNKNOWN, f"data indeks utama {primary} tidak tersedia/fresh"
    elif vix_forced_off:
        regime, reason = Regime.RISK_OFF, f"VIX {values['vix']:.2f} >= {cfg.vix.risk_off_above}"
    elif score >= cfg.thresholds.risk_on_min_score:
        regime, reason = Regime.RISK_ON, f"skor {score} >= {cfg.thresholds.risk_on_min_score}"
    elif score <= cfg.thresholds.risk_off_max_score:
        regime, reason = Regime.RISK_OFF, f"skor {score} <= {cfg.thresholds.risk_off_max_score}"
    else:
        regime, reason = Regime.NEUTRAL, "skor di antara ambang risk-on dan risk-off"

    return MarketRegime(market, regime, score, rules, as_of, sources,
                        {k: (round(v, 6) if isinstance(v, float) else v) for k, v in values.items()}, reason)


def required_symbols(market: str, cfg: MarketConfig) -> list[str]:
    mdef = cfg.markets[market]
    syms = list(mdef.indices)
    if mdef.use_vix:
        syms.append(cfg.vix.symbol)
    if mdef.use_us10y:
        syms.append(cfg.us10y.symbol)
    return syms


def symbol_calendar_market(symbol: str) -> str:
    """Kalender untuk simbol makro: ^JKSE ikut IDX, sisanya (indeks AS, VIX, TNX) ikut NYSE."""
    return "IDX" if symbol in ("^JKSE",) or symbol.endswith(".JK") else "NYSE"


def gather_and_assess(market: str, app_cfg, md, *, run_id: str | None = None, macro_fn=None) -> MarketRegime:
    """Ambil data yang dibutuhkan lewat MarketData lalu nilai regime."""
    from aldef.core.calendars import for_market

    mcfg = app_cfg.market
    bars = {}
    for sym in required_symbols(market, mcfg):
        cal_market = symbol_calendar_market(sym)
        bars[sym] = md.daily(sym, cal_market, for_market(cal_market, app_cfg.settings), run_id=run_id)
    fx = md.fx_history("USDIDR", days=60, run_id=run_id) if mcfg.markets[market].use_usdidr else None
    if macro_fn is None:
        from aldef.modules import macro as macro_mod

        macro_data = macro_mod.fetch(app_cfg, market, md.now().date())
    else:
        macro_data = macro_fn(market)
    return assess_regime(market, mcfg, bars, fx, macro_data)
