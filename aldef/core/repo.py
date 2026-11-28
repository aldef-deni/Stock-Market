"""Akses tulis/baca database (MySQL; SQLite untuk test). Satu-satunya tempat SQL ditulis."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from aldef.core import schema


def upsert(conn: Connection, table: sa.Table, values: dict, keys: Iterable[str]) -> None:
    """INSERT ... ON DUPLICATE KEY UPDATE (MySQL) / ON CONFLICT DO UPDATE (SQLite)."""
    keys = list(keys)
    update_cols = {k: v for k, v in values.items() if k not in keys}
    dialect = conn.dialect.name
    if dialect == "mysql":
        from sqlalchemy.dialects.mysql import insert

        stmt = insert(table).values(**values)
        stmt = stmt.on_duplicate_key_update(**update_cols) if update_cols else stmt.prefix_with("IGNORE")
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert

        stmt = insert(table).values(**values)
        stmt = (stmt.on_conflict_do_update(index_elements=keys, set_=update_cols) if update_cols
                else stmt.on_conflict_do_nothing(index_elements=keys))
    else:  # pragma: no cover
        raise NotImplementedError(dialect)
    conn.execute(stmt)


def record_fetch(engine: Engine | None, *, provider: str, dataset: str, ticker: str | None,
                 as_of: datetime | None, fetched_at: datetime, freshness: str, row_count: int | None,
                 note: str | None = None, run_id: str | None = None) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        conn.execute(schema.data_fetches.insert().values(
            run_id=run_id, provider=provider, dataset=dataset, ticker=ticker, as_of=as_of,
            fetched_at=fetched_at, freshness=freshness, row_count=row_count, note=note,
        ))


def save_fx_rate(engine: Engine | None, *, pair: str, rate_date: date, provider: str, rate: float,
                 as_of: datetime) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        upsert(conn, schema.fx_rates,
               dict(pair=pair, rate_date=rate_date, provider=provider, rate=rate, as_of=as_of),
               keys=["pair", "rate_date", "provider"])


def latest_fx_rate(engine: Engine | None, pair: str) -> dict | None:
    if engine is None:
        return None
    t = schema.fx_rates
    with engine.connect() as conn:
        row = conn.execute(sa.select(t).where(t.c.pair == pair).order_by(t.c.rate_date.desc()).limit(1)).first()
    return dict(row._mapping) if row else None


def fetch_all(engine: Engine, stmt) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(stmt)]


# --- runs ------------------------------------------------------------------------------
def start_run(engine: Engine | None, *, run_id: str, market: str | None, job: str, started_at: datetime,
              config_hash: str | None) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        conn.execute(schema.runs.insert().values(id=run_id, market=market, job=job, started_at=started_at,
                                                 status="running", config_hash=config_hash))


def finish_run(engine: Engine | None, *, run_id: str, finished_at: datetime, status: str,
               error: str | None = None) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        conn.execute(schema.runs.update().where(schema.runs.c.id == run_id)
                     .values(finished_at=finished_at, status=status, error=error))


def save_regime(engine: Engine | None, *, run_id: str | None, regime, created_at: datetime) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        conn.execute(schema.market_regimes.insert().values(
            run_id=run_id, market=regime.market, as_of=regime.as_of, regime=regime.regime.value,
            score=regime.score, rules=[r.model_dump(mode="json") for r in regime.rules],
            sources=[s.model_dump(mode="json") for s in regime.sources], created_at=created_at,
        ))


def save_signal(engine: Engine | None, *, run_id: str | None, signal, created_at: datetime) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        conn.execute(schema.signals.insert().values(
            run_id=run_id, market=signal.market, ticker=signal.ticker, setup=signal.setup,
            triggered=signal.triggered, as_of=signal.as_of, indicators=signal.indicators,
            rules=[r.model_dump(mode="json") for r in signal.rules], created_at=created_at,
        ))


# --- rekomendasi & keputusan ---------------------------------------------------------------
REC_JSON_FIELDS = ("scores", "rules_passed", "rules_failed", "risk_reasons", "data_freshness", "sources")


def find_duplicate(engine: Engine, rec) -> str | None:
    """ID rekomendasi lain dengan ticker/action/setup dan waktu data yang sama (job lain, sesi sama)."""
    t = schema.recommendations
    as_of = rec.data_freshness.as_of
    if as_of is None:
        return None
    stmt = sa.select(t.c.id).where(t.c.ticker == rec.ticker, t.c.action == rec.action.value,
                                   t.c.data_as_of == as_of)
    stmt = stmt.where(t.c.setup.is_(None) if rec.setup is None else t.c.setup == rec.setup)
    with engine.connect() as conn:
        row = conn.execute(stmt.limit(1)).first()
    return row.id if row else None


def save_recommendation(engine: Engine, rec, *, run_id: str | None, job: str | None) -> tuple[str, bool]:
    """Simpan rekomendasi. Return (id, created). Duplikat (sesi data sama) tidak dibuat ulang."""
    dup = find_duplicate(engine, rec)
    if dup:
        return dup, False
    d = rec.to_json_dict()
    values = {k: d[k] for k in ("id", "market", "ticker", "currency", "action", "setup", "entry", "stop_loss",
                                "target", "quantity", "unit", "max_loss", "max_loss_idr", "reward_risk",
                                "risk_verdict", "status")}
    values.update({k: d[k] for k in REC_JSON_FIELDS})
    values.update(created_at=rec.created_at, run_id=run_id, job=job, data_as_of=rec.data_freshness.as_of,
                  total_score=rec.scores.total)
    with engine.begin() as conn:
        conn.execute(schema.recommendations.insert().values(**values))
    return rec.id, True


def get_recommendation(engine: Engine, rec_id: str) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(sa.select(schema.recommendations).where(schema.recommendations.c.id == rec_id)).first()
    return dict(row._mapping) if row else None


def list_recommendations(engine: Engine, *, status: str | None = None, market: str | None = None,
                         ticker: str | None = None, limit: int = 50) -> list[dict]:
    t = schema.recommendations
    stmt = sa.select(t).order_by(t.c.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(t.c.status == status)
    if market:
        stmt = stmt.where(t.c.market == market)
    if ticker:
        stmt = stmt.where(t.c.ticker == ticker)
    return fetch_all(engine, stmt)


class DecisionError(ValueError):
    pass


def decide(engine: Engine, rec_id: str, decision: str, *, channel: str, decided_at: datetime,
           actor: str | None = None, note: str | None = None) -> dict:
    """Owner approval: hanya PENDING → APPROVED/REJECTED. BLOCKED tidak bisa di-approve."""
    decision = decision.upper()
    if decision not in ("APPROVED", "REJECTED"):
        raise DecisionError("keputusan harus APPROVED atau REJECTED")
    t = schema.recommendations
    with engine.begin() as conn:
        row = conn.execute(sa.select(t.c.status).where(t.c.id == rec_id)).first()
        if row is None:
            raise DecisionError(f"rekomendasi {rec_id} tidak ditemukan")
        if row.status != "PENDING":
            raise DecisionError(f"rekomendasi {rec_id} berstatus {row.status}; hanya PENDING yang bisa diputuskan")
        res = conn.execute(t.update().where(t.c.id == rec_id, t.c.status == "PENDING").values(status=decision))
        if res.rowcount != 1:  # balapan dengan proses lain
            raise DecisionError(f"rekomendasi {rec_id} sudah diputuskan oleh proses lain")
        conn.execute(schema.decisions.insert().values(recommendation_id=rec_id, decision=decision,
                                                      decided_at=decided_at, channel=channel, actor=actor,
                                                      note=note))
    return {"id": rec_id, "status": decision}


def latest_regimes(engine: Engine) -> list[dict]:
    t = schema.market_regimes
    out = []
    with engine.connect() as conn:
        for m in ("NASDAQ", "NYSE", "IDX"):
            row = conn.execute(sa.select(t).where(t.c.market == m).order_by(t.c.created_at.desc()).limit(1)).first()
            if row:
                out.append(dict(row._mapping))
    return out


def save_bearish(engine: Engine | None, *, run_id: str | None, market: str, assessment, created_at: datetime) -> None:
    if engine is None or assessment is None:
        return
    a = assessment
    with engine.begin() as conn:
        conn.execute(schema.bearish_alerts.insert().values(
            run_id=run_id, market=market, ticker=a.ticker, level=a.level, score=a.score, as_of=a.as_of,
            rules=[r.model_dump(mode="json") for r in a.rules], values=a.values, created_at=created_at,
        ))


def latest_bearish(engine: Engine | None, *, since: datetime, levels: tuple[str, ...] = ("WASPADA", "BEARISH"),
                   limit: int = 500) -> list[dict]:
    """Penilaian bearish TERAKHIR per ticker sejak `since`, hanya yang levelnya termasuk `levels`."""
    if engine is None:
        return []
    t = schema.bearish_alerts
    with engine.connect() as conn:
        rows = conn.execute(sa.select(t).where(t.c.created_at >= since)
                            .order_by(t.c.created_at.desc(), t.c.id.desc()).limit(limit)).all()
    seen, out = set(), []
    for r in rows:
        d = dict(r._mapping)
        if d["ticker"] in seen:
            continue
        seen.add(d["ticker"])
        if d["level"] in levels:
            out.append(d)
    order = {"BEARISH": 0, "WASPADA": 1}
    return sorted(out, key=lambda d: (order.get(d["level"], 9), -(d["score"] or 0), d["ticker"]))


def upsert_instrument(engine: Engine | None, **values) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        upsert(conn, schema.instruments, values, keys=["ticker"])


def get_instrument(engine: Engine | None, ticker: str) -> dict | None:
    if engine is None:
        return None
    with engine.connect() as conn:
        row = conn.execute(sa.select(schema.instruments).where(schema.instruments.c.ticker == ticker)).first()
    return dict(row._mapping) if row else None


# --- fundamental (cache) ---------------------------------------------------------------------
def get_fundamentals(engine: Engine | None, ticker: str) -> dict | None:
    if engine is None:
        return None
    t = schema.fundamentals
    with engine.connect() as conn:
        row = conn.execute(sa.select(t).where(t.c.ticker == ticker)).first()
    return dict(row._mapping) if row else None


def save_fundamentals(engine: Engine | None, *, ticker: str, market: str, data: dict, fetched_at: datetime) -> None:
    if engine is None:
        return
    with engine.begin() as conn:
        upsert(conn, schema.fundamentals, dict(ticker=ticker, market=market, sector=(data.get("sector") or None),
                                               provider=data.get("provider", "unknown"), fetched_at=fetched_at,
                                               data=data), keys=["ticker"])


def sector_pes(engine: Engine | None, market: str, sector: str | None, exclude: str) -> list[float]:
    """P/E (>0) peer di pasar & sektor yang sama dari cache fundamental."""
    if engine is None or not sector:
        return []
    t = schema.fundamentals
    with engine.connect() as conn:
        rows = conn.execute(sa.select(t.c.data).where(t.c.market == market, t.c.sector == sector,
                                                      t.c.ticker != exclude)).all()
    return [float(r.data["pe"]) for r in rows if isinstance(r.data, dict) and (r.data.get("pe") or 0) > 0]
