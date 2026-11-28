"""Migrasi, sinkronisasi skema, penyimpanan UTC, constraint, dan event log."""

import json
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext

from aldef.core import schema
from aldef.core.db import current_revision, head_revision
from aldef.core.events import EventLogger
from aldef.core.timeutil import utcnow

UTC = timezone.utc


def test_migration_reaches_head(engine):
    assert current_revision(engine) == head_revision() == "0006"


def test_migrations_match_schema(engine):
    """Migrasi Alembic harus identik dengan aldef/core/schema.py."""
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), schema.metadata)
    assert diff == []


def test_utc_roundtrip(engine):
    wib = timezone(timedelta(hours=7))
    started = datetime(2026, 11, 28, 9, 0, tzinfo=wib)
    with engine.begin() as c:
        c.execute(schema.runs.insert().values(id="r1", market="IDX", job="premarket",
                                              started_at=started, status="ok"))
        row = c.execute(sa.select(schema.runs.c.started_at)).one()
    assert row.started_at == datetime(2026, 11, 28, 2, 0, tzinfo=UTC)
    assert row.started_at.tzinfo is UTC


def test_naive_datetime_rejected_by_db_layer(engine):
    with pytest.raises(sa.exc.StatementError):
        with engine.begin() as c:
            c.execute(schema.runs.insert().values(id="r2", job="x", started_at=datetime(2026, 1, 1),
                                                  status="ok"))


def _rec_row(**kw):
    row = dict(id="rec1", created_at=utcnow(), market="IDX", ticker="BBRI.JK", currency="IDR",
               action="BUY", quantity=1, unit="lot", scores={}, rules_passed=[], rules_failed=[],
               risk_verdict="PASS", risk_reasons=[], data_freshness={}, sources=[], status="PENDING")
    row.update(kw)
    return row


def test_block_must_be_blocked_constraint(engine):
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as c:
            c.execute(schema.recommendations.insert().values(**_rec_row(risk_verdict="BLOCK")))


def test_single_decision_per_recommendation(engine):
    with engine.begin() as c:
        c.execute(schema.recommendations.insert().values(**_rec_row()))
        c.execute(schema.decisions.insert().values(recommendation_id="rec1", decision="APPROVED",
                                                   decided_at=utcnow(), channel="cli"))
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as c:
            c.execute(schema.decisions.insert().values(recommendation_id="rec1", decision="REJECTED",
                                                       decided_at=utcnow(), channel="cli"))


def test_event_logger_writes_jsonl_and_db(engine, tmp_logs):
    ev = EventLogger(tmp_logs, engine)
    ev.log("run_started", run_id="r1", market="IDX", at=datetime(2026, 11, 28, tzinfo=UTC))
    files = list(tmp_logs.glob("events-*.jsonl"))
    assert len(files) == 1
    line = json.loads(files[0].read_text(encoding="utf-8").strip())
    assert line["type"] == "run_started" and line["payload"]["at"] == "2026-11-28T00:00:00Z"
    with engine.connect() as c:
        row = c.execute(sa.select(schema.events)).one()
    assert row.type == "run_started" and row.payload["market"] == "IDX"


def test_event_logger_survives_db_failure(tmp_logs):
    broken = sa.create_engine("sqlite://")  # tidak dimigrasi → tabel events tidak ada
    ev = EventLogger(tmp_logs, broken)
    ev.log("something", x=1)
    lines = (tmp_logs / next(tmp_logs.iterdir()).name).read_text(encoding="utf-8").splitlines()
    types = [json.loads(l)["type"] for l in lines]
    assert types == ["something", "event_db_write_failed"]


@pytest.mark.mysql
def test_mysql_migration_and_roundtrip(mysql_engine):
    assert current_revision(mysql_engine) == head_revision()
    with mysql_engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), schema.metadata)
    assert diff == []
