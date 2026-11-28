"""Scheduler: jatuh tempo per kalender bursa (libur, DST, sesi IDX), kunci sekali-per-sesi, stale."""

from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from aldef.core import schema
from aldef.core.calendars import MarketCalendar
from aldef.pipeline import scheduler

UTC = timezone.utc
NYSE = MarketCalendar("NYSE", "XNYS")
IDX = MarketCalendar("IDX", "XIDX")


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def keys(jobs):
    return [(j.job, j.session, j.slot) for j in jobs]


# --- jatuh tempo ---------------------------------------------------------------------
def test_idx_premarket_due_at_0800_wib(cfg):
    assert scheduler.due_jobs("IDX", IDX, utc(2026, 12, 1, 0, 59), cfg) == []          # 07:59 WIB
    jobs = scheduler.due_jobs("IDX", IDX, utc(2026, 12, 1, 1, 0), cfg)                 # 08:00 WIB
    assert keys(jobs) == [("premarket", date(2026, 12, 1), "main")]


def test_idx_postclose_due_after_close(cfg):
    # close 15:50 WIB (08:50 UTC) + 30 menit = 16:20 WIB
    assert "postclose" not in [j.job for j in scheduler.due_jobs("IDX", IDX, utc(2026, 12, 1, 9, 19), cfg)]
    jobs = scheduler.due_jobs("IDX", IDX, utc(2026, 12, 1, 9, 20), cfg)
    assert ("postclose", date(2026, 12, 1), "main") in keys(jobs)


def test_postclose_grace_window(cfg):
    # 12 jam grace: 21:20 UTC masih boleh, 21:21 sudah tidak
    assert ("postclose", date(2026, 12, 1), "main") in keys(scheduler.due_jobs("IDX", IDX, utc(2026, 12, 1, 21, 20), cfg))
    assert "postclose" not in [j.job for j in scheduler.due_jobs("IDX", IDX, utc(2026, 12, 1, 21, 21), cfg)]


def test_nyse_premarket_follows_dst(cfg):
    # Musim dingin: open 14:30 UTC → premarket 13:30 UTC; musim panas: open 13:30 → 12:30
    assert keys(scheduler.due_jobs("NYSE", NYSE, utc(2026, 12, 1, 13, 30), cfg)) == \
        [("premarket", date(2026, 12, 1), "main")]
    assert scheduler.due_jobs("NYSE", NYSE, utc(2026, 12, 1, 12, 30), cfg) == []
    assert ("premarket", date(2027, 7, 1), "main") in keys(scheduler.due_jobs("NYSE", NYSE, utc(2027, 7, 1, 12, 30), cfg))


def test_no_premarket_on_holiday(cfg):
    # Thanksgiving 26 Nov 2026: premarket yang jatuh tempo adalah untuk 27 Nov
    jobs = scheduler.due_jobs("NYSE", NYSE, utc(2026, 11, 26, 14, 0), cfg)
    assert all(j.session != date(2026, 11, 26) for j in jobs)


def test_half_day_postclose(cfg):
    # 27 Nov 2026 half day: close 18:00 UTC → postclose 18:30 UTC
    jobs = scheduler.due_jobs("NYSE", NYSE, utc(2026, 11, 27, 18, 30), cfg)
    assert ("postclose", date(2026, 11, 27), "main") in keys(jobs)


def test_idx_weekend_nothing_new(cfg):
    # Sabtu siang: postclose Jumat sudah lewat grace, premarket Senin belum
    assert scheduler.due_jobs("IDX", IDX, utc(2026, 11, 28, 6, 0), cfg) == []


def test_intraday_slots(cfg):
    jobs_cfg = cfg.settings.jobs.model_copy(update={"intraday": cfg.settings.jobs.intraday.model_copy(
        update={"enabled": True, "interval_minutes": 60})})
    c = cfg.model_copy(update={"settings": cfg.settings.model_copy(update={"jobs": jobs_cfg})})
    # IDX open 02:00 UTC; 04:30 UTC → slot terakhir 04:00
    jobs = scheduler.due_jobs("IDX", IDX, utc(2026, 12, 1, 4, 30), c)
    assert ("intraday", date(2026, 12, 1), "0400") in keys(jobs)
    assert "intraday" not in [j.job for j in scheduler.due_jobs("IDX", IDX, utc(2026, 12, 1, 2, 30), c)]


def test_upcoming(cfg):
    up = scheduler.upcoming(cfg, utc(2026, 11, 28, 6, 0), n=1)
    first = up[0]
    assert (first.market, first.job, first.session) == ("IDX", "premarket", date(2026, 11, 30))


# --- kunci & stale ----------------------------------------------------------------------
JOB = scheduler.DueJob("IDX", "premarket", date(2026, 12, 1), "main", utc(2026, 12, 1, 1, 0))


def test_claim_only_once(engine):
    assert scheduler.claim(engine, JOB, utc(2026, 12, 1, 1, 0)) is not None
    assert scheduler.claim(engine, JOB, utc(2026, 12, 1, 1, 5)) is None


def test_mark_stale(engine):
    jid = scheduler.claim(engine, JOB, utc(2026, 12, 1, 1, 0))
    assert scheduler.mark_stale(engine, utc(2026, 12, 1, 3, 0), hours=3) == 0
    assert scheduler.mark_stale(engine, utc(2026, 12, 1, 4, 1), hours=3) == 1
    row = engine.connect().execute(sa.select(schema.scheduled_jobs).where(schema.scheduled_jobs.c.id == jid)).one()
    assert row.status == "stale"


# --- tick end-to-end ---------------------------------------------------------------------
def test_tick_runs_due_jobs_once(make_svc_factory, engine):
    now = utc(2026, 12, 1, 1, 5)  # 08:05 WIB: premarket IDX jatuh tempo
    svc = make_svc_factory(now)
    called = []
    res = scheduler.tick(svc, markets=["IDX"], after_run=lambda s, run: called.append(run.job))
    assert [(r.job.job, r.status) for r in res] == [("premarket", "ok")]
    assert called == ["premarket"]
    res2 = scheduler.tick(svc, markets=["IDX"])
    assert [(r.job.job, r.status) for r in res2] == [("premarket", "skipped")]
    row = engine.connect().execute(sa.select(schema.scheduled_jobs)).one()
    assert row.status == "ok" and row.run_id


def test_tick_dry_run_does_not_claim(make_svc_factory, engine):
    svc = make_svc_factory(utc(2026, 12, 1, 1, 5))
    res = scheduler.tick(svc, markets=["IDX"], dry_run=True)
    assert [r.status for r in res] == ["due"]
    assert engine.connect().execute(sa.select(sa.func.count()).select_from(schema.scheduled_jobs)).scalar() == 0


def test_tick_records_error_and_notify_failure_isolated(make_svc_factory, engine, monkeypatch):
    svc = make_svc_factory(utc(2026, 12, 1, 1, 5))
    import aldef.pipeline.runner as runner

    def boom(*a, **k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(runner, "run_market", boom)
    res = scheduler.tick(svc, markets=["IDX"])
    assert res[0].status == "error" and "provider down" in res[0].error
    row = engine.connect().execute(sa.select(schema.scheduled_jobs)).one()
    assert row.status == "error"


def test_tick_requires_db(make_svc_factory):
    svc = make_svc_factory(utc(2026, 12, 1, 1, 5))
    svc.engine = None
    with pytest.raises(RuntimeError, match="database"):
        scheduler.tick(svc)
