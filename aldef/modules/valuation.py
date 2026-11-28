"""Modul valuasi (fundamental) — rule-based, ambang di config/valuation.yaml.

Aturan:
- val_profitable          : profit margin > 0 (perusahaan untung)
- val_pe_max              : P/E (trailing) ≤ max_pe           (tidak berlaku bila rugi)
- val_pe_vs_sector        : P/E ≤ median P/E sektor × mult    (bila peer ≥ min_sector_peers)
- val_pb_max              : 0 < P/B ≤ max_pb                  (P/B negatif = ekuitas negatif → gagal)
- val_roe_min             : ROE ≥ min_roe
- val_debt_equity_max     : Debt/Equity ≤ max                 (sering kosong untuk bank)
- val_market_cap_min      : kapitalisasi pasar ≥ minimum per mata uang

Data kosong → aturan dicatat dengan nilai None tetapi TIDAK dihitung dalam skor (tidak ditebak).
Skor = % aturan lulus di antara aturan yang datanya tersedia.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime

from aldef.core.config import ValuationConfig
from aldef.core.models import RuleResult, Source
from aldef.core.rules import check


@dataclass
class ValuationAssessment:
    score: float | None                 # None = tidak ada data sama sekali
    rules: list[RuleResult]
    values: dict = field(default_factory=dict)
    source: Source | None = None
    peers: int = 0
    sector_median_pe: float | None = None

    @property
    def scored(self) -> list[RuleResult]:
        return [r for r in self.rules if r.value is not None]


def assess(fund: dict | None, currency: str, cfg: ValuationConfig, *, peer_pes: list[float] | None = None,
           fetched_at: datetime | None = None) -> ValuationAssessment:
    provider = (fund or {}).get("provider", "yfinance")
    src = Source(provider=provider, as_of=fetched_at, note="data fundamental (tidak resmi)")
    kw = dict(source=provider, as_of=fetched_at)
    f = fund or {}
    pe, pb, roe, de = f.get("pe"), f.get("pb"), f.get("roe"), f.get("debt_to_equity")
    margin, mcap = f.get("profit_margin"), f.get("market_cap")
    miss = " [data tidak tersedia — tidak dihitung]"
    pe_ok = pe if (pe is not None and pe > 0) else None

    peers = [p for p in (peer_pes or []) if p and p > 0]
    median = statistics.median(peers) if len(peers) >= cfg.min_sector_peers else None
    rules = [
        check("val_profitable", margin, ">", 0, message="profit margin (perusahaan untung)" + ("" if margin is not None else miss), **kw),
        check("val_pe_max", pe_ok, "<=", cfg.max_pe,
              message="P/E trailing" + ("" if pe_ok is not None else " [tidak berlaku: rugi / data kosong — tidak dihitung]"), **kw),
        check("val_pe_vs_sector", pe_ok if median is not None else None, "<=",
              round(median * cfg.pe_vs_sector_mult, 4) if median is not None else None,
              message=(f"P/E vs {cfg.pe_vs_sector_mult}× median sektor ({len(peers)} peer)" if median is not None
                       else f"peer sektor kurang ({len(peers)} < {cfg.min_sector_peers}) — tidak dihitung"), **kw),
        check("val_pb_max", pb, "between", (0.0001, cfg.max_pb),
              message="Price to Book (negatif = ekuitas negatif)" + ("" if pb is not None else miss), **kw),
        check("val_roe_min", roe, ">=", cfg.min_roe, message="Return on Equity" + ("" if roe is not None else miss), **kw),
        check("val_debt_equity_max", de, "<=", cfg.max_debt_to_equity,
              message="Debt/Equity (%)" + ("" if de is not None else miss), **kw),
        check("val_market_cap_min", mcap, ">=", cfg.min_market_cap.USD if currency == "USD" else cfg.min_market_cap.IDR,
              message=f"kapitalisasi pasar ({currency})" + ("" if mcap is not None else miss), **kw),
    ]
    for r in rules:  # pesan sendiri sudah menjelaskan data kosong; buang akhiran generik check()
        if r.value is None:
            r.message = r.message.replace(" [data missing/stale]", "")
    scored = [r for r in rules if r.value is not None]
    score = round(100.0 * sum(r.passed for r in scored) / len(scored), 2) if scored else None
    values = {k: f.get(k) for k in ("pe", "forward_pe", "pb", "ps", "roe", "debt_to_equity", "profit_margin",
                                     "market_cap", "dividend_yield", "sector", "industry")}
    return ValuationAssessment(score, rules, values, src, len(peers), median)
