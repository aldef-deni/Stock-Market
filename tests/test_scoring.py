"""Scoring: skor total tertimbang dan penentuan action."""

import pytest

from aldef.core.models import Action
from aldef.pipeline import scoring


def test_total_weighted(cfg):
    s = {"market": 100, "trading": 100, "news": 50, "portfolio": 100}
    assert scoring.total_score(s, cfg.scoring) == pytest.approx(92.5)  # 25 + 45 + 7.5 + 15


def test_total_zero(cfg):
    assert scoring.total_score({}, cfg.scoring) == 0


def test_build_scores(cfg):
    sc = scoring.build_scores(40, 80, 60, 100, cfg.scoring)
    assert sc.total == pytest.approx(0.25 * 40 + 0.45 * 80 + 0.15 * 60 + 0.15 * 100)


def test_buy_requires_trigger_and_total(cfg):
    a, rules = scoring.entry_action(True, 100, 70, cfg.scoring, 70)
    assert a == Action.BUY and all(r.passed for r in rules)
    a, _ = scoring.entry_action(True, 100, 60, cfg.scoring, 70)  # triggered tapi total < 65
    assert a == Action.WATCH


def test_watch_needs_trading_closeness(cfg):
    assert scoring.entry_action(False, 66.7, 77.5, cfg.scoring, 70)[0] is None  # total tinggi, setup jauh
    assert scoring.entry_action(False, 87.5, 60, cfg.scoring, 70)[0] == Action.WATCH
    assert scoring.entry_action(False, 87.5, 50, cfg.scoring, 70)[0] is None
