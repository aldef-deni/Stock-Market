"""Helper evaluasi aturan → RuleResult yang bisa dilacak (nilai aktual vs ambang).

Nilai None (data missing/stale) SELALU menghasilkan aturan gagal dengan pesan jelas;
tidak pernah dianggap lulus.
"""

from __future__ import annotations

import math
import operator
from datetime import datetime
from typing import Any, Iterable

from aldef.core.models import DataPoint, Freshness, RuleResult

_OPS = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}


def _clean(v: Any) -> Any:
    if isinstance(v, float):
        if math.isnan(v):
            return None
        return round(v, 6)
    return v


def check(
    rule: str,
    value: Any,
    op: str,
    threshold: Any,
    *,
    message: str = "",
    source: str | None = None,
    as_of: datetime | None = None,
) -> RuleResult:
    """Bandingkan `value <op> threshold`. op: > >= < <= == != between in not_in is."""
    value = _clean(value)
    threshold = _clean(threshold)
    threshold_missing = threshold is None and op in _OPS
    if isinstance(threshold, (tuple, list)) and op == "between":
        threshold_missing = any(t is None for t in threshold)
    if value is None or threshold_missing:
        return RuleResult(
            rule=rule, passed=False, value=None, threshold=threshold, op=op,
            message=(message + " " if message else "") + "[data missing/stale]",
            source=source, as_of=as_of,
        )
    if op in _OPS:
        passed = bool(_OPS[op](value, threshold))
    elif op == "between":
        lo, hi = threshold
        passed = lo <= value <= hi
    elif op == "in":
        passed = value in threshold
    elif op == "not_in":
        passed = value not in threshold
    elif op == "is":
        passed = value is threshold or value == threshold
    else:
        raise ValueError(f"Operator tidak dikenal: {op}")
    return RuleResult(
        rule=rule, passed=passed, value=value, threshold=threshold, op=op,
        message=message, source=source, as_of=as_of,
    )


def check_point(rule: str, dp: DataPoint, op: str, threshold: Any, *, message: str = "") -> RuleResult:
    """Seperti `check` tapi dari DataPoint — membawa sumber & waktu, dan gagal jika tidak fresh."""
    value = dp.value if dp.freshness == Freshness.OK else None
    msg = message
    if dp.freshness != Freshness.OK:
        msg = f"{message} (data {dp.freshness.value})".strip()
    return check(rule, value, op, threshold, message=msg, source=dp.source.provider, as_of=dp.source.as_of)


def flag(rule: str, passed: bool, *, value: Any = None, message: str = "", source: str | None = None,
         as_of: datetime | None = None) -> RuleResult:
    """Aturan boolean langsung (mis. 'stop_loss_present')."""
    return RuleResult(rule=rule, passed=bool(passed), value=_clean(value), op="is", threshold=True,
                      message=message, source=source, as_of=as_of)


def split(results: Iterable[RuleResult]) -> tuple[list[RuleResult], list[RuleResult]]:
    passed, failed = [], []
    for r in results:
        (passed if r.passed else failed).append(r)
    return passed, failed
