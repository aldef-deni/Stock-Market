"""Scheduler per pasar berbasis kalender bursa — tanpa daemon.

`tick()` dipanggil berkala (cron tiap 5 menit di cPanel, atau `loop()` di Docker). Setiap tick:
1. tandai job "running" yang macet sebagai `stale`,
2. hitung job yang jatuh tempo dari kalender bursa (libur & DST otomatis),
3. klaim job lewat UNIQUE (market, job, session_date, slot) — tick yang tumpang-tindih
   tidak akan menjalankan job yang sama dua kali,
4. jalankan pipeline, simpan status, lalu panggil hook notifikasi.

Aturan jatuh tempo (offset di settings.yaml → jobs):
- premarket : open − N menit ≤ sekarang < close sesi berjalan/berikutnya
- intraday  : (jika aktif) slot terakhir open + k×interval yang sudah lewat, selama sesi buka
- postclose : close + N menit ≤ sekarang ≤ jatuh tempo + grace (sesi terakhir yang sudah close)
"""

from __future__ import annotations

import time
import traceback
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from aldef.core import schema
from aldef.core.calendars import MarketCalendar, for_market
from aldef.core.config import AppConfig
from aldef.core.timeutil import utcnow


@dataclass(frozen=True)
class DueJob:
    market: str
    job: str
    session: date
    slot: str
    due_at: datetime

    @property
    def key(self) -> tuple:
        return (self.market, self.job, self.session, self.slot)


def due_jobs(market: str, cal: MarketCalendar, now: datetime, cfg: AppConfig) -> list[DueJob]:
    jobs = cfg.settings.jobs
    sch = cfg.settings.scheduler
    out: list[DueJob] = []

    nxt = cal.next_session(now)  # sesi yang sedang berjalan atau berikutnya
    pre_due = nxt.open_utc - timedelta(minutes=jobs.premarket.minutes_before_open)
    if pre_due <= now < nxt.close_utc:
        out.append(DueJob(market, "premarket", nxt.session, "main", pre_due))

    if jobs.intraday.enabled and nxt.open_utc <= now < nxt.close_utc:
        step = timedelta(minutes=jobs.intraday.interval_minutes)
        slot = nxt.open_utc + step
        last = None
        while slot < nxt.close_utc and slot <= now:
            last = slot
            slot += step
        if last is not None:
            out.append(DueJob(market, "intraday", nxt.session, last.strftime("%H%M"), last))

    prev = cal.last_closed_session(now)
    st = cal.session_times(prev)
    post_due = st.close_utc + timedelta(minutes=jobs.postclose.minutes_after_close)
    if post_due <= now <= post_due + timedelta(hours=sch.postclose_grace_hours):
        out.append(DueJob(market, "postclose", prev, "main", post_due))
    return out


def mark_stale(engine: Engine, now: datetime, hours: float) -> int:
    t = schema.scheduled_jobs
    with engine.begin() as conn:
        res = conn.execute(t.update().where(t.c.status == "running",
                                            t.c.started_at < now - timedelta(hours=hours))
                           .values(status="stale", finished_at=now, error="job macet / proses terhenti"))
    return res.rowcount or 0


def claim(engine: Engine, job: DueJob, now: datetime) -> int | None:
    """Klaim job. Return id baris, atau None jika sudah pernah diklaim (oleh tick lain/sebelumnya)."""
    try:
        with engine.begin() as conn:
            res = conn.execute(schema.scheduled_jobs.insert().values(
                market=job.market, job=job.job, session_date=job.session, slot=job.slot,
                due_at=job.due_at, started_at=now, status="running"))
            return int(res.inserted_primary_key[0])
    except sa.exc.IntegrityError:
        return None


def finish(engine: Engine, job_id: int, *, status: str, now: datetime, run_id: str | None = None,
           error: str | None = None) -> None:
    t = schema.scheduled_jobs
    with engine.begin() as conn:
        conn.execute(t.update().where(t.c.id == job_id)
                     .values(status=status, finished_at=now, run_id=run_id, error=error))


@dataclass
class TickResult:
    job: DueJob
    status: str                 # "ok" | "error" | "skipped" (sudah diklaim)
    run_id: str | None = None
    error: str | None = None
    recommendations: int = 0


def tick(svc, *, markets: list[str] | None = None, dry_run: bool = False,
         after_run: Callable | None = None) -> list[TickResult]:
    """Satu putaran scheduler. `svc` = runner.Services dengan engine (wajib DB)."""
    from aldef.pipeline.runner import run_market

    cfg: AppConfig = svc.cfg
    if svc.engine is None:
        raise RuntimeError("Scheduler membutuhkan database (kunci job per sesi)")
    now = svc.now_fn()
    stale = mark_stale(svc.engine, now, cfg.settings.scheduler.stale_running_hours)
    if stale:
        svc.events.log("scheduler_stale_jobs", "WARNING", count=stale)

    results: list[TickResult] = []
    for market in markets or cfg.settings.scheduler.markets:
        for job in due_jobs(market, for_market(market, cfg.settings), now, cfg):
            if dry_run:
                results.append(TickResult(job, "due"))
                continue
            job_id = claim(svc.engine, job, svc.now_fn())
            if job_id is None:
                results.append(TickResult(job, "skipped"))
                continue
            svc.events.log("scheduler_job_started", market=market, job=job.job,
                           session=job.session.isoformat(), slot=job.slot)
            try:
                run = run_market(svc, market, job.job)
            except Exception as exc:
                finish(svc.engine, job_id, status="error", now=svc.now_fn(), error=repr(exc))
                svc.events.log("scheduler_job_failed", "ERROR", market=market, job=job.job, error=repr(exc),
                               trace=traceback.format_exc(limit=6))
                results.append(TickResult(job, "error", error=repr(exc)))
                continue
            finish(svc.engine, job_id, status="ok", now=svc.now_fn(), run_id=run.run_id)
            results.append(TickResult(job, "ok", run.run_id, recommendations=len(run.recommendations)))
            if after_run is not None:
                try:
                    after_run(svc, run)
                except Exception as exc:  # notifikasi gagal tidak membatalkan job
                    svc.events.log("notify_failed", "ERROR", run_id=run.run_id, error=repr(exc))
    return results


def upcoming(cfg: AppConfig, now: datetime | None = None, n: int = 3) -> list[DueJob]:
    """Jadwal job berikutnya per pasar (untuk `aldef scheduler status`)."""
    now = now or utcnow()
    jobs = cfg.settings.jobs
    out = []
    for market in cfg.settings.scheduler.markets:
        cal = for_market(market, cfg.settings)
        at = now
        for _ in range(n):
            st = cal.next_session(at)
            pre = st.open_utc - timedelta(minutes=jobs.premarket.minutes_before_open)
            post = st.close_utc + timedelta(minutes=jobs.postclose.minutes_after_close)
            if pre > now:
                out.append(DueJob(market, "premarket", st.session, "main", pre))
            out.append(DueJob(market, "postclose", st.session, "main", post))
            at = st.close_utc + timedelta(minutes=1)
    return sorted(out, key=lambda j: j.due_at)


def loop(make_svc: Callable, interval_seconds: int, after_run: Callable | None = None,
         max_ticks: int | None = None) -> None:  # pragma: no cover - loop tak berujung
    n = 0
    while max_ticks is None or n < max_ticks:
        svc = make_svc()
        try:
            tick(svc, after_run=after_run)
        except Exception as exc:
            svc.events.log("scheduler_tick_failed", "ERROR", error=repr(exc))
        n += 1
        time.sleep(interval_seconds)
