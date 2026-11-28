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


def fetch_all(engine: Engine, stmt) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(stmt)]
