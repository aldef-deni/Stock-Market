"""Model data inti.

Prinsip: setiap angka punya sumber dan waktu (DataPoint), data kosong/telat
ditandai eksplisit (Freshness), setiap keputusan punya daftar aturan (RuleResult).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from aldef.core.timeutil import ensure_utc, iso_utc, utcnow


class Freshness(StrEnum):
    OK = "ok"
    STALE = "stale"
    MISSING = "missing"


class Action(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    WATCH = "WATCH"


class RiskVerdict(StrEnum):
    PASS = "PASS"
    BLOCK = "BLOCK"


class Status(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    BLOCKED = "BLOCKED"


class _Base(BaseModel):
    model_config = ConfigDict(use_enum_values=False)

    @field_validator("*", mode="before")
    @classmethod
    def _utc(cls, v):
        if isinstance(v, datetime):
            return ensure_utc(v)
        return v


class Source(_Base):
    """Asal sebuah angka/berita."""

    provider: str
    as_of: datetime | None = None
    url: str | None = None
    note: str | None = None

    @field_serializer("as_of")
    def _ser(self, v):
        return iso_utc(v)


class DataPoint(_Base):
    """Nilai tunggal + sumber + waktu + status kesegaran."""

    name: str
    value: float | None
    source: Source
    freshness: Freshness = Freshness.OK

    @classmethod
    def missing(cls, name: str, provider: str, note: str | None = None) -> "DataPoint":
        return cls(
            name=name,
            value=None,
            source=Source(provider=provider, note=note),
            freshness=Freshness.MISSING,
        )

    @property
    def usable(self) -> bool:
        return self.freshness == Freshness.OK and self.value is not None


class RuleResult(_Base):
    """Hasil satu aturan: nama, lulus/gagal, nilai aktual vs ambang."""

    rule: str
    passed: bool
    value: Any = None
    threshold: Any = None
    op: str | None = None
    message: str = ""
    source: str | None = None
    as_of: datetime | None = None

    @field_serializer("as_of")
    def _ser(self, v):
        return iso_utc(v)


MarketLit = Literal["NASDAQ", "NYSE", "IDX"]


class Scores(_Base):
    market: float = 0.0
    trading: float = 0.0
    news: float = 0.0
    portfolio: float = 0.0
    valuation: float | None = None   # modul valuasi (fundamental); None = data tidak tersedia
    total: float = 0.0


class DataFreshness(_Base):
    provider: str
    as_of: datetime | None
    status: Freshness = Freshness.OK

    @field_serializer("as_of")
    def _ser(self, v):
        return iso_utc(v)


class Recommendation(_Base):
    """Format rekomendasi sesuai spesifikasi."""

    id: str
    created_at: datetime = Field(default_factory=utcnow)
    market: MarketLit
    ticker: str
    currency: Literal["USD", "IDR"]
    action: Action
    setup: str | None = None
    entry: float | None = None
    stop_loss: float | None = None
    target: float | None = None
    quantity: int = 0
    unit: Literal["share", "lot"]
    max_loss: float | None = None
    max_loss_idr: float | None = None
    reward_risk: float | None = None
    scores: Scores = Scores()
    rules_passed: list[RuleResult] = []
    rules_failed: list[RuleResult] = []
    risk_verdict: RiskVerdict
    risk_reasons: list[RuleResult] = []
    data_freshness: DataFreshness
    sources: list[Source] = []
    status: Status = Status.PENDING

    @field_serializer("created_at")
    def _ser(self, v):
        return iso_utc(v)

    def model_post_init(self, context: Any, /) -> None:
        # Aturan tak bisa ditawar: risk BLOCK ⇒ status BLOCKED.
        if self.risk_verdict == RiskVerdict.BLOCK:
            self.status = Status.BLOCKED

    def to_json_dict(self) -> dict:
        return self.model_dump(mode="json")
