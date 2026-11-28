"""Merakit Services dari config (provider nyata, MySQL, event logger)."""

from __future__ import annotations

from aldef.core.config import AppConfig
from aldef.core.db import current_revision, head_revision, make_engine
from aldef.core.events import EventLogger
from aldef.core.marketdata import MarketData
from aldef.pipeline.runner import Services


class SchemaOutdated(RuntimeError):
    pass


def build_engine(cfg: AppConfig):
    engine = make_engine(cfg.database_url())
    cur, head = current_revision(engine), head_revision()
    if cur != head:
        raise SchemaOutdated(f"Skema database di revisi {cur}, terbaru {head}. Jalankan: aldef db upgrade")
    return engine


def build_services(cfg: AppConfig, *, use_db: bool = True) -> Services:
    engine = build_engine(cfg) if use_db else None
    events = EventLogger(cfg.logs_dir, engine)
    md = MarketData.from_config(cfg, engine=engine, events=events)
    return Services(cfg=cfg, md=md, events=events, engine=engine)
