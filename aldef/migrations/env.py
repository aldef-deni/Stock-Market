"""Alembic env — dipanggil secara programatik dari aldef.core.db (tanpa alembic.ini)."""

from __future__ import annotations

import os

from alembic import context

from aldef.core.db import make_engine
from aldef.core.schema import UTCDateTime, metadata

config = context.config
target_metadata = metadata


def _render_item(type_, obj, autogen_context):
    # Agar migrasi autogenerate menulis `UTCDateTime()` (sudah di-import di template).
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "UTCDateTime()"
    return False


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
        render_item=_render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


connection = config.attributes.get("connection")
if connection is not None:
    _run(connection)
else:
    engine = config.attributes.get("engine") or make_engine(os.environ["DATABASE_URL"])
    with engine.begin() as conn:
        _run(conn)
