"""Skema database (SQLAlchemy Core) — target produksi MySQL 8 (InnoDB, utf8mb4).

Konvensi:
- Semua kolom waktu = `UTCDateTime`: disimpan DATETIME(6) dalam UTC (naive di DB),
  dibaca kembali sebagai datetime aware UTC. Datetime naive ditolak saat tulis.
- Kolom JSON memakai tipe JSON native MySQL.
- Struktur di sini HARUS sinkron dengan migrasi Alembic (dicek oleh tests/test_db.py).
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.types import TypeDecorator

from aldef.core.timeutil import UTC, ensure_utc


class UTCDateTime(TypeDecorator):
    impl = sa.DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "mysql":
            return dialect.type_descriptor(mysql.DATETIME(fsp=6))
        return dialect.type_descriptor(sa.DateTime())

    def process_bind_param(self, value: datetime | None, dialect):
        if value is None:
            return None
        return ensure_utc(value).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


# BIGINT auto-increment di MySQL; INTEGER di SQLite (agar autoincrement jalan di test).
BigId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

MYSQL_OPTS = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}

metadata = sa.MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)

runs = sa.Table(
    "runs", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("market", sa.String(10), nullable=True),
    sa.Column("job", sa.String(20), nullable=False),
    sa.Column("started_at", UTCDateTime(), nullable=False),
    sa.Column("finished_at", UTCDateTime(), nullable=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("config_hash", sa.String(32), nullable=True),
    sa.Column("error", sa.Text(), nullable=True),
    **MYSQL_OPTS,
)

instruments = sa.Table(
    "instruments", metadata,
    sa.Column("ticker", sa.String(20), primary_key=True),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("exchange", sa.String(20), nullable=True),
    sa.Column("name", sa.String(255), nullable=True),
    sa.Column("sector", sa.String(100), nullable=True),
    sa.Column("industry", sa.String(150), nullable=True),
    sa.Column("board", sa.String(30), nullable=True),
    sa.Column("currency", sa.String(3), nullable=False),
    sa.Column("unit", sa.String(5), nullable=False),
    sa.Column("lot_size", sa.Integer(), nullable=False),
    sa.Column("is_etf", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("source", sa.String(50), nullable=False),
    sa.Column("updated_at", UTCDateTime(), nullable=False),
    sa.Index("ix_instruments_market", "market"),
    **MYSQL_OPTS,
)

data_fetches = sa.Table(
    "data_fetches", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("run_id", sa.String(40), nullable=True),
    sa.Column("provider", sa.String(30), nullable=False),
    sa.Column("dataset", sa.String(30), nullable=False),
    sa.Column("ticker", sa.String(20), nullable=True),
    sa.Column("as_of", UTCDateTime(), nullable=True),
    sa.Column("fetched_at", UTCDateTime(), nullable=False),
    sa.Column("freshness", sa.String(10), nullable=False),
    sa.Column("row_count", sa.Integer(), nullable=True),
    sa.Column("note", sa.Text(), nullable=True),
    sa.CheckConstraint("freshness IN ('ok','stale','missing')", name="freshness"),
    sa.Index("ix_data_fetches_ticker_fetched", "ticker", "fetched_at"),
    **MYSQL_OPTS,
)

fx_rates = sa.Table(
    "fx_rates", metadata,
    sa.Column("pair", sa.String(10), primary_key=True),
    sa.Column("rate_date", sa.Date(), primary_key=True),
    sa.Column("provider", sa.String(30), primary_key=True),
    sa.Column("rate", sa.Float(), nullable=False),
    sa.Column("as_of", UTCDateTime(), nullable=False),
    **MYSQL_OPTS,
)

market_regimes = sa.Table(
    "market_regimes", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("run_id", sa.String(40), nullable=True),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("as_of", UTCDateTime(), nullable=True),
    sa.Column("regime", sa.String(12), nullable=False),
    sa.Column("score", sa.Float(), nullable=True),
    sa.Column("rules", sa.JSON(), nullable=False),
    sa.Column("sources", sa.JSON(), nullable=False),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Index("ix_market_regimes_market_created", "market", "created_at"),
    **MYSQL_OPTS,
)

signals = sa.Table(
    "signals", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("run_id", sa.String(40), nullable=True),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("ticker", sa.String(20), nullable=False),
    sa.Column("setup", sa.String(50), nullable=False),
    sa.Column("triggered", sa.Boolean(), nullable=False),
    sa.Column("as_of", UTCDateTime(), nullable=True),
    sa.Column("indicators", sa.JSON(), nullable=False),
    sa.Column("rules", sa.JSON(), nullable=False),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Index("ix_signals_ticker_created", "ticker", "created_at"),
    **MYSQL_OPTS,
)

news_items = sa.Table(
    "news_items", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("url_hash", sa.String(64), nullable=False),
    sa.Column("ticker", sa.String(20), nullable=True),
    sa.Column("market", sa.String(10), nullable=True),
    sa.Column("kind", sa.String(10), nullable=False),
    sa.Column("source", sa.String(100), nullable=False),
    sa.Column("url", sa.Text(), nullable=False),
    sa.Column("title", sa.Text(), nullable=False),
    sa.Column("published_at", UTCDateTime(), nullable=True),
    sa.Column("fetched_at", UTCDateTime(), nullable=False),
    sa.Column("tags", sa.JSON(), nullable=False),
    sa.Column("sentiment", sa.Float(), nullable=True),
    sa.UniqueConstraint("url_hash", "ticker", name="uq_news_items_url_hash_ticker"),
    sa.CheckConstraint("kind IN ('rss','filing')", name="kind"),
    sa.Index("ix_news_items_ticker_published", "ticker", "published_at"),
    **MYSQL_OPTS,
)

ipos = sa.Table(
    "ipos", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("ticker", sa.String(20), nullable=False),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("company", sa.String(255), nullable=True),
    sa.Column("listing_date", sa.Date(), nullable=True),
    sa.Column("offer_price", sa.Float(), nullable=True),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("source", sa.String(50), nullable=False),
    sa.Column("url", sa.Text(), nullable=True),
    sa.Column("ret_d1", sa.Float(), nullable=True),
    sa.Column("ret_d5", sa.Float(), nullable=True),
    sa.Column("ret_d20", sa.Float(), nullable=True),
    sa.Column("avg_volume", sa.Float(), nullable=True),
    sa.Column("updated_at", UTCDateTime(), nullable=False),
    sa.UniqueConstraint("ticker", "market", name="uq_ipos_ticker_market"),
    **MYSQL_OPTS,
)

recommendations = sa.Table(
    "recommendations", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("run_id", sa.String(40), nullable=True),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("ticker", sa.String(20), nullable=False),
    sa.Column("currency", sa.String(3), nullable=False),
    sa.Column("action", sa.String(5), nullable=False),
    sa.Column("setup", sa.String(50), nullable=True),
    sa.Column("entry", sa.Float(), nullable=True),
    sa.Column("stop_loss", sa.Float(), nullable=True),
    sa.Column("target", sa.Float(), nullable=True),
    sa.Column("quantity", sa.Integer(), nullable=False),
    sa.Column("unit", sa.String(5), nullable=False),
    sa.Column("max_loss", sa.Float(), nullable=True),
    sa.Column("max_loss_idr", sa.Float(), nullable=True),
    sa.Column("reward_risk", sa.Float(), nullable=True),
    sa.Column("scores", sa.JSON(), nullable=False),
    sa.Column("rules_passed", sa.JSON(), nullable=False),
    sa.Column("rules_failed", sa.JSON(), nullable=False),
    sa.Column("risk_verdict", sa.String(5), nullable=False),
    sa.Column("risk_reasons", sa.JSON(), nullable=False),
    sa.Column("data_freshness", sa.JSON(), nullable=False),
    sa.Column("sources", sa.JSON(), nullable=False),
    sa.Column("status", sa.String(10), nullable=False),
    sa.Column("job", sa.String(20), nullable=True),
    sa.Column("data_as_of", UTCDateTime(), nullable=True),   # waktu bar terakhir → kunci dedupe
    sa.Column("total_score", sa.Float(), nullable=True),
    sa.CheckConstraint("status IN ('PENDING','APPROVED','REJECTED','BLOCKED')", name="status"),
    sa.CheckConstraint("action IN ('BUY','SELL','HOLD','WATCH')", name="action"),
    sa.CheckConstraint("risk_verdict IN ('PASS','BLOCK')", name="risk_verdict"),
    sa.CheckConstraint("risk_verdict = 'PASS' OR status = 'BLOCKED'", name="block_means_blocked"),
    sa.Index("ix_recommendations_status", "status"),
    sa.Index("ix_recommendations_market_created", "market", "created_at"),
    sa.Index("ix_recommendations_dedupe", "ticker", "action", "setup", "data_as_of"),
    **MYSQL_OPTS,
)

decisions = sa.Table(
    "decisions", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("recommendation_id", sa.String(40), sa.ForeignKey("recommendations.id"), nullable=False),
    sa.Column("decision", sa.String(10), nullable=False),
    sa.Column("decided_at", UTCDateTime(), nullable=False),
    sa.Column("channel", sa.String(12), nullable=False),
    sa.Column("actor", sa.String(100), nullable=True),
    sa.Column("note", sa.Text(), nullable=True),
    sa.UniqueConstraint("recommendation_id", name="uq_decisions_recommendation_id"),
    sa.CheckConstraint("decision IN ('APPROVED','REJECTED')", name="decision"),
    **MYSQL_OPTS,
)

scheduled_jobs = sa.Table(
    "scheduled_jobs", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("job", sa.String(20), nullable=False),
    sa.Column("session_date", sa.Date(), nullable=False),
    sa.Column("slot", sa.String(10), nullable=False),          # "main" atau "HHMM" (UTC) untuk intraday
    sa.Column("due_at", UTCDateTime(), nullable=False),
    sa.Column("started_at", UTCDateTime(), nullable=False),
    sa.Column("finished_at", UTCDateTime(), nullable=True),
    sa.Column("status", sa.String(10), nullable=False),
    sa.Column("run_id", sa.String(40), nullable=True),
    sa.Column("error", sa.Text(), nullable=True),
    # Kunci "sekali per sesi": cron yang tumpang-tindih tidak menjalankan job yang sama dua kali.
    sa.UniqueConstraint("market", "job", "session_date", "slot", name="uq_scheduled_jobs_key"),
    sa.CheckConstraint("status IN ('running','ok','error','stale')", name="status"),
    sa.Index("ix_scheduled_jobs_started", "started_at"),
    **MYSQL_OPTS,
)

notifications = sa.Table(
    "notifications", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("recommendation_id", sa.String(40), nullable=True),
    sa.Column("channel", sa.String(12), nullable=False),
    sa.Column("kind", sa.String(20), nullable=False),          # "recommendation" | "summary" | "test"
    sa.Column("chat_id", sa.String(32), nullable=True),
    sa.Column("message_id", sa.String(32), nullable=True),
    sa.Column("status", sa.String(10), nullable=False),        # "sent" | "error"
    sa.Column("error", sa.Text(), nullable=True),
    sa.Column("sent_at", UTCDateTime(), nullable=False),
    sa.Index("ix_notifications_rec", "recommendation_id"),
    **MYSQL_OPTS,
)

paper_trades = sa.Table(
    "paper_trades", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("recommendation_id", sa.String(40), sa.ForeignKey("recommendations.id"), nullable=False),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("ticker", sa.String(20), nullable=False),
    sa.Column("currency", sa.String(3), nullable=False),
    sa.Column("setup", sa.String(50), nullable=True),
    sa.Column("unit", sa.String(5), nullable=False),
    sa.Column("quantity", sa.Integer(), nullable=False),
    sa.Column("shares", sa.Integer(), nullable=False),
    sa.Column("entry_at", UTCDateTime(), nullable=False),
    sa.Column("entry_price", sa.Float(), nullable=False),
    sa.Column("stop_loss", sa.Float(), nullable=False),
    sa.Column("target", sa.Float(), nullable=False),
    sa.Column("exit_at", UTCDateTime(), nullable=True),
    sa.Column("exit_price", sa.Float(), nullable=True),
    sa.Column("exit_reason", sa.String(20), nullable=True),
    sa.Column("sessions_held", sa.Integer(), nullable=True),
    sa.Column("fees", sa.Float(), nullable=False),
    sa.Column("pnl", sa.Float(), nullable=True),
    sa.Column("pnl_idr", sa.Float(), nullable=True),
    sa.Column("r_multiple", sa.Float(), nullable=True),
    sa.Column("return_pct", sa.Float(), nullable=True),
    sa.Column("last_price", sa.Float(), nullable=True),
    sa.Column("last_price_at", UTCDateTime(), nullable=True),
    sa.Column("status", sa.String(10), nullable=False),
    sa.Column("updated_at", UTCDateTime(), nullable=False),
    sa.UniqueConstraint("recommendation_id", name="uq_paper_trades_recommendation_id"),
    sa.CheckConstraint("status IN ('open','closed')", name="status"),
    sa.Index("ix_paper_trades_status", "status"),
    **MYSQL_OPTS,
)

backtest_runs = sa.Table(
    "backtest_runs", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("setup", sa.String(50), nullable=False),
    sa.Column("period_start", sa.Date(), nullable=True),
    sa.Column("period_end", sa.Date(), nullable=True),
    sa.Column("tickers", sa.JSON(), nullable=False),
    sa.Column("params", sa.JSON(), nullable=False),
    sa.Column("metrics", sa.JSON(), nullable=False),
    sa.Column("benchmark", sa.JSON(), nullable=False),
    sa.Column("trades", sa.JSON(), nullable=False),
    sa.Column("config_hash", sa.String(32), nullable=True),
    sa.Index("ix_backtest_runs_market_setup", "market", "setup", "created_at"),
    **MYSQL_OPTS,
)

fundamentals = sa.Table(
    "fundamentals", metadata,
    sa.Column("ticker", sa.String(20), primary_key=True),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("sector", sa.String(100), nullable=True),
    sa.Column("provider", sa.String(30), nullable=False),
    sa.Column("fetched_at", UTCDateTime(), nullable=False),
    sa.Column("data", sa.JSON(), nullable=False),
    sa.Index("ix_fundamentals_market_sector", "market", "sector"),
    **MYSQL_OPTS,
)

bearish_alerts = sa.Table(
    "bearish_alerts", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("run_id", sa.String(40), nullable=True),
    sa.Column("market", sa.String(10), nullable=False),
    sa.Column("ticker", sa.String(20), nullable=False),
    sa.Column("level", sa.String(10), nullable=False),
    sa.Column("score", sa.Float(), nullable=True),
    sa.Column("as_of", UTCDateTime(), nullable=True),
    sa.Column("rules", sa.JSON(), nullable=False),
    sa.Column("values", sa.JSON(), nullable=False),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Index("ix_bearish_alerts_ticker_created", "ticker", "created_at"),
    sa.Index("ix_bearish_alerts_created", "created_at"),
    **MYSQL_OPTS,
)

events = sa.Table(
    "events", metadata,
    sa.Column("id", BigId, primary_key=True, autoincrement=True),
    sa.Column("ts", UTCDateTime(), nullable=False),
    sa.Column("level", sa.String(10), nullable=False),
    sa.Column("type", sa.String(60), nullable=False),
    sa.Column("run_id", sa.String(40), nullable=True),
    sa.Column("ticker", sa.String(20), nullable=True),
    sa.Column("payload", sa.JSON(), nullable=False),
    sa.Index("ix_events_ts", "ts"),
    sa.Index("ix_events_type", "type"),
    **MYSQL_OPTS,
)
