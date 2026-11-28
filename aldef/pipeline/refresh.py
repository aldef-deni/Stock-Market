"""Refresh manual dari dashboard: jalankan pipeline watchlist sekarang, di proses latar belakang.

Kenapa proses terpisah (bukan di dalam request web)? Satu run per pasar bisa 1–2 menit, sedangkan
request di hosting (Passenger/LiteSpeed) bisa terputus oleh timeout, dan worker web bisa dimatikan
saat idle. Proses terpisah (`aldef refresh-job <id>`, sesi baru) tidak terikat siklus hidup worker.

Status disimpan di tabel `scheduled_jobs` (job = "manual"), jadi tampil juga di menu Run & Job.
Data harga diambil ulang (cache dilewati); rekomendasi tetap dedupe per sesi data.
"""

from __future__ import annotations

import os
import subprocess
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from aldef.core import schema

JOB = "manual"
STALE_MINUTES = 20  # job manual "running" lebih lama dari ini dianggap macet → boleh refresh lagi


def active_jobs(engine: Engine, now: datetime) -> list[dict]:
    t = schema.scheduled_jobs
    with engine.connect() as conn:
        rows = conn.execute(sa.select(t).where(t.c.job == JOB, t.c.status == "running",
                                               t.c.started_at >= now - timedelta(minutes=STALE_MINUTES))).all()
    return [dict(r._mapping) for r in rows]


def request(engine: Engine, markets: list[str], now: datetime) -> list[int]:
    """Buat job manual per pasar (kecuali sudah ada yang berjalan untuk pasar itu). Return id job."""
    running = {j["market"]: j["id"] for j in active_jobs(engine, now)}
    ids = []
    for m in markets:
        if m in running:
            ids.append(running[m])
            continue
        with engine.begin() as conn:
            res = conn.execute(schema.scheduled_jobs.insert().values(
                market=m, job=JOB, session_date=now.date(), slot=now.strftime("%H%M%S")[:10] + m[:1],
                due_at=now, started_at=now, status="running"))
            ids.append(int(res.inserted_primary_key[0]))
    return ids


def spawn(job_id: int, root: Path) -> None:
    """Jalankan `aldef refresh-job <id>` sebagai proses terpisah (tidak menunggu)."""
    env = dict(os.environ, ALDEF_HOME=str(root), OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    log = open(Path(root) / "logs" / "refresh.log", "a", encoding="utf-8")
    kwargs = {"cwd": str(root), "env": env, "stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:  # pragma: no cover - Windows (pengembangan lokal)
        # BREAKAWAY: lepas dari "job object" induk agar tidak ikut dimatikan saat induk selesai.
        flags = (subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000))
        kwargs["creationflags"] = flags
    try:
        subprocess.Popen([sys.executable, "-m", "aldef.cli", "refresh-job", str(job_id)], **kwargs)
    except OSError:
        if os.name == "posix":
            raise
        kwargs["creationflags"] &= ~getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)  # job tak izinkan breakaway
        subprocess.Popen([sys.executable, "-m", "aldef.cli", "refresh-job", str(job_id)], **kwargs)
    finally:
        log.close()


def execute(svc, job_id: int) -> dict:
    """Dipanggil oleh proses latar belakang (atau langsung di test)."""
    from aldef.pipeline import scheduler
    from aldef.pipeline.runner import run_market

    t = schema.scheduled_jobs
    with svc.engine.connect() as conn:
        row = conn.execute(sa.select(t).where(t.c.id == job_id)).first()
    if row is None or row.status != "running":
        return {"id": job_id, "status": "skipped"}
    svc.md.ttl = timedelta(0)  # refresh = ambil data terbaru, lewati cache
    svc.events.log("manual_refresh_started", market=row.market, job_id=job_id)
    try:
        run = run_market(svc, row.market, JOB)
    except Exception as exc:
        scheduler.finish(svc.engine, job_id, status="error", now=svc.now_fn(), error=repr(exc)[:500])
        svc.events.log("manual_refresh_failed", "ERROR", market=row.market, error=repr(exc),
                       trace=traceback.format_exc(limit=6))
        return {"id": job_id, "status": "error", "error": repr(exc)}
    scheduler.finish(svc.engine, job_id, status="ok", now=svc.now_fn(), run_id=run.run_id)
    created = sum(1 for x in run.tickers if x.recommendation is not None and x.created)
    svc.events.log("manual_refresh_done", market=row.market, run_id=run.run_id, created=created,
                   recommendations=len(run.recommendations))
    return {"id": job_id, "status": "ok", "run_id": run.run_id, "created": created,
            "recommendations": len(run.recommendations)}


def status(engine: Engine, ids: list[int]) -> list[dict]:
    t, r, rec = schema.scheduled_jobs, schema.runs, schema.recommendations
    out = []
    with engine.connect() as conn:
        for row in conn.execute(sa.select(t).where(t.c.id.in_(ids))).all():
            d = {"id": row.id, "market": row.market, "status": row.status, "started_at": row.started_at.isoformat(),
                 "finished_at": row.finished_at.isoformat() if row.finished_at else None,
                 "run_id": row.run_id, "error": row.error}
            if row.run_id:
                d["recommendations"] = conn.execute(sa.select(sa.func.count()).select_from(rec)
                                                    .where(rec.c.run_id == row.run_id)).scalar()
            out.append(d)
    return out


def last_runs(engine: Engine) -> dict[str, dict]:
    """Waktu run terakhir yang sukses per pasar (semua job)."""
    r = schema.runs
    out = {}
    with engine.connect() as conn:
        for m in ("IDX", "NASDAQ", "NYSE"):
            row = conn.execute(sa.select(r).where(r.c.market == m, r.c.status == "ok")
                               .order_by(r.c.finished_at.desc()).limit(1)).first()
            if row:
                out[m] = {"finished_at": row.finished_at, "job": row.job}
    return out
