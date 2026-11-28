"""Penggabungan skor modul & penentuan action (rule-based, bobot di config/scoring.yaml)."""

from __future__ import annotations

from aldef.core.config import ScoringConfig
from aldef.core.models import Action, RuleResult, Scores
from aldef.core.rules import check, flag

MODULES = ("market", "trading", "news", "portfolio", "valuation")
NEUTRAL = 50.0  # skor modul tanpa data (dipakai hanya bila modul itu diberi bobot)


def total_score(scores: dict[str, float | None], cfg: ScoringConfig) -> float:
    w = cfg.weights.model_dump()
    denom = sum(w[m] for m in MODULES)
    total = 0.0
    for m in MODULES:
        v = scores.get(m, 0.0)
        total += w[m] * float(NEUTRAL if v is None else v)
    return round(total / denom, 2)


def build_scores(market: float, trading: float, news: float, portfolio: float, cfg: ScoringConfig,
                 valuation: float | None = None) -> Scores:
    s = {"market": market, "trading": trading, "news": news, "portfolio": portfolio, "valuation": valuation}
    return Scores(**{k: (None if v is None else round(v, 2)) for k, v in s.items()}, total=total_score(s, cfg))


def entry_action(triggered: bool, trading_score: float, total: float, cfg: ScoringConfig,
                 watch_min_trading: float) -> tuple[Action | None, list[RuleResult]]:
    """Untuk saham yang BELUM dimiliki: BUY / WATCH / None (tidak ada rekomendasi)."""
    t = cfg.thresholds
    rules = [
        flag("setup_triggered", triggered, value=triggered, message="semua aturan setup terpenuhi"),
        check("total_score_buy_min", total, ">=", t.buy_min_total, message="skor total minimum untuk BUY"),
    ]
    if triggered and total >= t.buy_min_total:
        return Action.BUY, rules
    # WATCH harus didorong kedekatan setup (skor trading), bukan hanya skor modul lain.
    watch = total >= t.watch_min_total and trading_score >= watch_min_trading
    rules.append(flag("watch_criteria", watch, value={"total": total, "trading": trading_score},
                      message=f"total >= {t.watch_min_total} dan skor trading >= {watch_min_trading}"))
    return (Action.WATCH if watch else None), rules
