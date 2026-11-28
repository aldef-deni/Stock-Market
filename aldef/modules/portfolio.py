"""Modul portfolio: posisi multi-mata uang dari data/portfolio.json, valuasi, P/L USD & IDR,
aturan keluar (SELL/HOLD), skor diversifikasi kandidat, dan jadwal dividen.

Harga yang tidak fresh tetap ditampilkan, tapi ditandai dan TIDAK memicu sinyal keluar.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from aldef.core.config import PortfolioConfig, RiskConfig
from aldef.core.fx import FxUnavailable, convert
from aldef.core.marketdata import Bars
from aldef.core.models import Action, DataPoint, Freshness, RuleResult, Source
from aldef.core.rules import check, flag
from aldef.modules import indicators as ind
from aldef.modules.risk import ExposurePosition

CURRENCY = {"NASDAQ": "USD", "NYSE": "USD", "IDX": "IDR"}
UNIT = {"NASDAQ": "share", "NYSE": "share", "IDX": "lot"}


# --- file format ------------------------------------------------------------------
class Position(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticker: str
    market: Literal["NASDAQ", "NYSE", "IDX"]
    quantity: int = Field(gt=0)
    unit: Literal["share", "lot"]
    avg_price: float = Field(gt=0)
    opened_at: date | None = None
    stop_loss: float | None = Field(None, gt=0)
    target: float | None = Field(None, gt=0)
    sector: str | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _unit_matches_market(self):
        if self.unit != UNIT[self.market]:
            raise ValueError(f"{self.ticker}: unit untuk {self.market} harus '{UNIT[self.market]}'")
        if self.market == "IDX" and not self.ticker.endswith(".JK"):
            raise ValueError(f"{self.ticker}: ticker IDX wajib berakhiran .JK")
        return self

    @property
    def currency(self) -> str:
        return CURRENCY[self.market]

    def shares(self, lot_size: int) -> int:
        return self.quantity * (lot_size if self.unit == "lot" else 1)


class Dividend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticker: str
    ex_date: date
    pay_date: date | None = None
    amount_per_share: float | None = None
    currency: Literal["USD", "IDR"]
    source: str = "manual"


class PortfolioFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    updated_at: datetime | None = None
    positions: list[Position] = []
    dividends: list[Dividend] = []

    @model_validator(mode="after")
    def _unique(self):
        tickers = [p.ticker for p in self.positions]
        dup = {t for t in tickers if tickers.count(t) > 1}
        if dup:
            raise ValueError(f"Ticker duplikat di portfolio: {sorted(dup)} (gabungkan menjadi satu posisi)")
        return self


def load_portfolio(path: Path) -> tuple[PortfolioFile, str | None]:
    """Kembalikan (portfolio, catatan). File tidak ada → portfolio kosong + catatan."""
    path = Path(path)
    if not path.exists():
        return PortfolioFile(), f"{path.name} tidak ditemukan — portfolio dianggap kosong"
    data = json.loads(path.read_text(encoding="utf-8"))
    return PortfolioFile.model_validate(data), None


# --- valuasi --------------------------------------------------------------------------
@dataclass
class PositionValue:
    position: Position
    shares: int
    currency: str
    last_price: DataPoint
    cost: float
    market_value: float | None
    pnl: float | None
    pnl_pct: float | None
    market_value_idr: float | None
    pnl_idr: float | None
    pnl_usd: float | None

    @property
    def ticker(self) -> str:
        return self.position.ticker


@dataclass
class PortfolioSnapshot:
    positions: list[PositionValue]
    totals: dict[str, dict[str, float | None]]        # per mata uang: cost, value, pnl
    total_value_idr: float | None
    total_pnl_idr: float | None
    usdidr: DataPoint | None
    notes: list[str] = field(default_factory=list)

    def exposures(self) -> list[ExposurePosition]:
        """Untuk modul risk. Jika harga tidak tersedia, pakai cost (konservatif & tercatat)."""
        out = []
        for pv in self.positions:
            value = pv.market_value if pv.market_value is not None else pv.cost
            out.append(ExposurePosition(pv.ticker, pv.position.market, pv.currency, value, pv.position.sector))
        return out

    def held(self) -> set[str]:
        return {pv.ticker for pv in self.positions}


def _conv(amount, ccy, to, fx):
    if amount is None:
        return None
    try:
        return round(convert(amount, ccy, to, fx), 2)
    except FxUnavailable:
        return None


def value_portfolio(pf: PortfolioFile, prices: dict[str, Bars], risk: RiskConfig,
                    usdidr: DataPoint | None) -> PortfolioSnapshot:
    rows: list[PositionValue] = []
    notes: list[str] = []
    totals: dict[str, dict[str, float | None]] = {}
    for p in pf.positions:
        lot = risk.markets[p.market].lot_size
        shares = p.shares(lot)
        bars = prices.get(p.ticker)
        last = bars.last("close", f"{p.ticker}.close") if bars else DataPoint.missing(f"{p.ticker}.close", "none")
        cost = shares * p.avg_price
        price = last.value  # tampilkan walau stale; status ikut ditandai
        mv = shares * price if price is not None else None
        pnl = mv - cost if mv is not None else None
        pnl_pct = round(100 * pnl / cost, 4) if pnl is not None else None
        if last.freshness != Freshness.OK:
            notes.append(f"{p.ticker}: harga {last.freshness.value}")
        rows.append(PositionValue(
            p, shares, p.currency, last, cost, mv, pnl, pnl_pct,
            _conv(mv, p.currency, "IDR", usdidr), _conv(pnl, p.currency, "IDR", usdidr),
            _conv(pnl, p.currency, "USD", usdidr),
        ))
        t = totals.setdefault(p.currency, {"cost": 0.0, "value": 0.0, "pnl": 0.0})
        t["cost"] += cost
        t["value"] = None if (t["value"] is None or mv is None) else t["value"] + mv
        t["pnl"] = None if (t["pnl"] is None or pnl is None) else t["pnl"] + pnl
    total_idr = total_pnl_idr = 0.0
    for pv in rows:
        total_idr = None if (total_idr is None or pv.market_value_idr is None) else total_idr + pv.market_value_idr
        total_pnl_idr = None if (total_pnl_idr is None or pv.pnl_idr is None) else total_pnl_idr + pv.pnl_idr
    if rows and total_idr is None:
        notes.append("total IDR tidak dihitung: ada harga atau kurs yang tidak tersedia")
    return PortfolioSnapshot(rows, totals, total_idr if rows else 0.0, total_pnl_idr if rows else 0.0,
                             usdidr, notes)


# --- aturan keluar -----------------------------------------------------------------------
@dataclass
class ExitSignal:
    ticker: str
    market: str
    action: Action
    rules: list[RuleResult]
    price: float | None
    as_of: datetime | None
    source: Source | None

    @property
    def triggered_rules(self) -> list[RuleResult]:
        return [r for r in self.rules if r.passed and r.rule != "data_fresh"]


def exit_signal(pv: PositionValue, bars: Bars | None, cfg: PortfolioConfig, *, bearish=None) -> ExitSignal:
    """Aturan di sini bermakna 'kondisi keluar terpenuhi' (passed=True → alasan SELL)."""
    p = pv.position
    er = cfg.exit_rules
    fresh = bars is not None and bars.freshness == Freshness.OK and not bars.df.empty
    src, as_of = (bars.provider, bars.as_of) if bars else (None, None)
    close = pv.last_price.value if fresh else None
    rules = [flag("data_fresh", fresh, value=bars.freshness.value if bars else "missing",
                  message="harga wajib fresh untuk sinyal keluar", source=src, as_of=as_of)]
    if er.stop_hit:
        rules.append(check("stop_hit", close, "<=", p.stop_loss, message="close <= stop loss posisi",
                           source=src, as_of=as_of))
    if er.target_hit:
        rules.append(check("target_hit", close, ">=", p.target, message="close >= target posisi",
                           source=src, as_of=as_of))
    if er.trend_break_ema and bars is not None and not bars.df.empty:
        e = ind.ema(bars.df["close"], er.trend_break_ema).dropna()
        ema_v = float(e.iloc[-1]) if len(e) else None
        rules.append(check(f"close_below_ema{er.trend_break_ema}", close, "<", ema_v,
                           message=f"close < EMA{er.trend_break_ema} (tren patah)", source=src, as_of=as_of))
    if bearish is not None:  # modules.bearish.BearishAssessment (config/bearish.yaml → portfolio_exit)
        rules.append(flag("bearish_trend", fresh and bearish.level == "BEARISH", value=bearish.level,
                          message="peringatan bearish terkonfirmasi (tren turun)", source=src, as_of=as_of))
    exit_hits = [r for r in rules[1:] if r.passed]
    action = Action.SELL if fresh and exit_hits else Action.HOLD
    return ExitSignal(p.ticker, p.market, action, rules, close, as_of, bars.source if bars else None)


# --- skor kandidat & dividen ----------------------------------------------------------------
def candidate_score(ticker: str, sector: str | None, currency: str, snap: PortfolioSnapshot,
                    risk: RiskConfig, cfg: PortfolioConfig) -> tuple[float, list[RuleResult]]:
    """Skor 0-100: makin terkonsentrasi sektor kandidat di portfolio, makin rendah."""
    held = ticker in snap.held()
    rules = [flag("not_already_held", not held, value=held, message="kandidat belum ada di portfolio")]
    if held:
        return 0.0, rules
    if not sector:
        rules.append(check("sector_known", None, "is", True, message="sektor kandidat tidak diketahui"))
        return cfg.score.unknown_sector, rules
    cap = getattr(risk.capital.per_currency, currency) if risk.capital.mode == "per_currency" \
        else risk.capital.total_idr
    same = 0.0
    for e in snap.exposures():
        if e.sector != sector:
            continue
        if risk.capital.mode == "per_currency":
            if e.currency == currency:
                same += e.market_value
        else:
            v = _conv(e.market_value, e.currency, "IDR", snap.usdidr)
            if v is None:
                rules.append(check("sector_exposure_known", None, ">=", 0, message="kurs tidak tersedia"))
                return cfg.score.unknown_sector, rules
            same += v
    pct = 100 * same / cap if cap else 0.0
    limit = risk.rules.max_exposure_per_sector_pct
    score = max(0.0, min(100.0, 100 * (1 - pct / limit)))
    rules.append(check("sector_concentration", round(pct, 4), "<", limit,
                       message=f"eksposur sektor {sector} saat ini (% modal)"))
    return round(score, 2), rules


def upcoming_dividends(pf: PortfolioFile, today: date, days: int, extra: list | None = None) -> list[dict]:
    """Gabungan dividen manual (portfolio.json) + event dari provider (CorporateEvent ex_dividend)."""
    horizon = today + timedelta(days=days)
    held = {p.ticker for p in pf.positions}
    out = []
    for d in pf.dividends:
        if d.ticker in held and today <= d.ex_date <= horizon:
            out.append({"ticker": d.ticker, "ex_date": d.ex_date, "pay_date": d.pay_date,
                        "amount_per_share": d.amount_per_share, "currency": d.currency, "source": d.source})
    known = {(r["ticker"], r["ex_date"]) for r in out}
    for ev in extra or []:
        if ev.kind == "ex_dividend" and ev.ticker in held and today <= ev.date <= horizon \
                and (ev.ticker, ev.date) not in known:
            out.append({"ticker": ev.ticker, "ex_date": ev.date, "pay_date": None,
                        "amount_per_share": ev.value, "currency": None, "source": ev.provider})
    return sorted(out, key=lambda r: r["ex_date"])
