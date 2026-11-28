"""Pencatatan event: setiap event ditulis ke JSONL (`logs/events-YYYYMMDD.jsonl`, tanggal UTC)
DAN ke tabel `events`. JSONL ditulis lebih dulu, jadi kalau database gagal,
jejak tetap ada dan kegagalannya ikut dicatat.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.engine import Engine

from aldef.core import schema
from aldef.core.timeutil import iso_utc, utcnow

log = logging.getLogger("aldef")


def _default(o: Any):
    if isinstance(o, datetime):
        return iso_utc(o)
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    if hasattr(o, "isoformat"):
        return o.isoformat()
    return str(o)


class EventLogger:
    def __init__(self, logs_dir: Path, engine: Engine | None = None):
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.engine = engine

    def _jsonl_path(self, ts: datetime) -> Path:
        return self.logs_dir / f"events-{ts:%Y%m%d}.jsonl"

    def log(
        self,
        type: str,
        level: str = "INFO",
        *,
        run_id: str | None = None,
        ticker: str | None = None,
        **payload: Any,
    ) -> dict:
        ts = utcnow()
        # Normalisasi payload agar bisa di-serialisasi JSON (sama untuk file & DB).
        payload = json.loads(json.dumps(payload, default=_default, ensure_ascii=False))
        record = {"ts": iso_utc(ts), "level": level, "type": type, "run_id": run_id,
                  "ticker": ticker, "payload": payload}
        with self._jsonl_path(ts).open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        if self.engine is not None:
            try:
                with self.engine.begin() as conn:
                    conn.execute(schema.events.insert().values(
                        ts=ts, level=level, type=type, run_id=run_id, ticker=ticker, payload=payload,
                    ))
            except Exception as exc:  # DB down → jangan hilangkan event
                err = {"ts": iso_utc(utcnow()), "level": "ERROR", "type": "event_db_write_failed",
                       "run_id": run_id, "ticker": ticker,
                       "payload": {"original_type": type, "error": repr(exc)}}
                with self._jsonl_path(ts).open("a", encoding="utf-8") as f:
                    f.write(json.dumps(err, ensure_ascii=False) + "\n")
                log.error("Gagal menulis event ke DB: %s", exc)
        getattr(log, level.lower(), log.info)("%s %s", type, payload)
        return record
