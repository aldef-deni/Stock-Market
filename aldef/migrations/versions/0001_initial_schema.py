"""initial schema — target MySQL 8 (InnoDB, utf8mb4)

Revision ID: 0001
Revises: 
Create Date: 2026-11-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from aldef.core.schema import UTCDateTime


revision: str = '0001'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('data_fetches',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=True),
    sa.Column('provider', sa.String(length=30), nullable=False),
    sa.Column('dataset', sa.String(length=30), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=True),
    sa.Column('as_of', UTCDateTime(), nullable=True),
    sa.Column('fetched_at', UTCDateTime(), nullable=False),
    sa.Column('freshness', sa.String(length=10), nullable=False),
    sa.Column('row_count', sa.Integer(), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.CheckConstraint("freshness IN ('ok','stale','missing')", name=op.f('ck_data_fetches_freshness')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_data_fetches')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('data_fetches', schema=None) as batch_op:
        batch_op.create_index('ix_data_fetches_ticker_fetched', ['ticker', 'fetched_at'], unique=False)

    op.create_table('events',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('ts', UTCDateTime(), nullable=False),
    sa.Column('level', sa.String(length=10), nullable=False),
    sa.Column('type', sa.String(length=60), nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=True),
    sa.Column('ticker', sa.String(length=20), nullable=True),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_events')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('events', schema=None) as batch_op:
        batch_op.create_index('ix_events_ts', ['ts'], unique=False)
        batch_op.create_index('ix_events_type', ['type'], unique=False)

    op.create_table('fx_rates',
    sa.Column('pair', sa.String(length=10), nullable=False),
    sa.Column('rate_date', sa.Date(), nullable=False),
    sa.Column('provider', sa.String(length=30), nullable=False),
    sa.Column('rate', sa.Float(), nullable=False),
    sa.Column('as_of', UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('pair', 'rate_date', 'provider', name=op.f('pk_fx_rates')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    op.create_table('instruments',
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('market', sa.String(length=10), nullable=False),
    sa.Column('exchange', sa.String(length=20), nullable=True),
    sa.Column('name', sa.String(length=255), nullable=True),
    sa.Column('sector', sa.String(length=100), nullable=True),
    sa.Column('industry', sa.String(length=150), nullable=True),
    sa.Column('board', sa.String(length=30), nullable=True),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('unit', sa.String(length=5), nullable=False),
    sa.Column('lot_size', sa.Integer(), nullable=False),
    sa.Column('is_etf', sa.Boolean(), server_default=sa.text('0'), nullable=False),
    sa.Column('source', sa.String(length=50), nullable=False),
    sa.Column('updated_at', UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('ticker', name=op.f('pk_instruments')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('instruments', schema=None) as batch_op:
        batch_op.create_index('ix_instruments_market', ['market'], unique=False)

    op.create_table('ipos',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('market', sa.String(length=10), nullable=False),
    sa.Column('company', sa.String(length=255), nullable=True),
    sa.Column('listing_date', sa.Date(), nullable=True),
    sa.Column('offer_price', sa.Float(), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('source', sa.String(length=50), nullable=False),
    sa.Column('url', sa.Text(), nullable=True),
    sa.Column('ret_d1', sa.Float(), nullable=True),
    sa.Column('ret_d5', sa.Float(), nullable=True),
    sa.Column('ret_d20', sa.Float(), nullable=True),
    sa.Column('avg_volume', sa.Float(), nullable=True),
    sa.Column('updated_at', UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ipos')),
    sa.UniqueConstraint('ticker', 'market', name='uq_ipos_ticker_market'),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    op.create_table('market_regimes',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=True),
    sa.Column('market', sa.String(length=10), nullable=False),
    sa.Column('as_of', UTCDateTime(), nullable=True),
    sa.Column('regime', sa.String(length=12), nullable=False),
    sa.Column('score', sa.Float(), nullable=True),
    sa.Column('rules', sa.JSON(), nullable=False),
    sa.Column('sources', sa.JSON(), nullable=False),
    sa.Column('created_at', UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_market_regimes')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('market_regimes', schema=None) as batch_op:
        batch_op.create_index('ix_market_regimes_market_created', ['market', 'created_at'], unique=False)

    op.create_table('news_items',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('url_hash', sa.String(length=64), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=True),
    sa.Column('market', sa.String(length=10), nullable=True),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('source', sa.String(length=100), nullable=False),
    sa.Column('url', sa.Text(), nullable=False),
    sa.Column('title', sa.Text(), nullable=False),
    sa.Column('published_at', UTCDateTime(), nullable=True),
    sa.Column('fetched_at', UTCDateTime(), nullable=False),
    sa.Column('tags', sa.JSON(), nullable=False),
    sa.Column('sentiment', sa.Float(), nullable=True),
    sa.CheckConstraint("kind IN ('rss','filing')", name=op.f('ck_news_items_kind')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_news_items')),
    sa.UniqueConstraint('url_hash', 'ticker', name='uq_news_items_url_hash_ticker'),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('news_items', schema=None) as batch_op:
        batch_op.create_index('ix_news_items_ticker_published', ['ticker', 'published_at'], unique=False)

    op.create_table('recommendations',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=True),
    sa.Column('created_at', UTCDateTime(), nullable=False),
    sa.Column('market', sa.String(length=10), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('action', sa.String(length=5), nullable=False),
    sa.Column('setup', sa.String(length=50), nullable=True),
    sa.Column('entry', sa.Float(), nullable=True),
    sa.Column('stop_loss', sa.Float(), nullable=True),
    sa.Column('target', sa.Float(), nullable=True),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('unit', sa.String(length=5), nullable=False),
    sa.Column('max_loss', sa.Float(), nullable=True),
    sa.Column('max_loss_idr', sa.Float(), nullable=True),
    sa.Column('reward_risk', sa.Float(), nullable=True),
    sa.Column('scores', sa.JSON(), nullable=False),
    sa.Column('rules_passed', sa.JSON(), nullable=False),
    sa.Column('rules_failed', sa.JSON(), nullable=False),
    sa.Column('risk_verdict', sa.String(length=5), nullable=False),
    sa.Column('risk_reasons', sa.JSON(), nullable=False),
    sa.Column('data_freshness', sa.JSON(), nullable=False),
    sa.Column('sources', sa.JSON(), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.CheckConstraint("action IN ('BUY','SELL','HOLD','WATCH')", name=op.f('ck_recommendations_action')),
    sa.CheckConstraint("risk_verdict = 'PASS' OR status = 'BLOCKED'", name=op.f('ck_recommendations_block_means_blocked')),
    sa.CheckConstraint("risk_verdict IN ('PASS','BLOCK')", name=op.f('ck_recommendations_risk_verdict')),
    sa.CheckConstraint("status IN ('PENDING','APPROVED','REJECTED','BLOCKED')", name=op.f('ck_recommendations_status')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_recommendations')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('recommendations', schema=None) as batch_op:
        batch_op.create_index('ix_recommendations_market_created', ['market', 'created_at'], unique=False)
        batch_op.create_index('ix_recommendations_status', ['status'], unique=False)

    op.create_table('runs',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('market', sa.String(length=10), nullable=True),
    sa.Column('job', sa.String(length=20), nullable=False),
    sa.Column('started_at', UTCDateTime(), nullable=False),
    sa.Column('finished_at', UTCDateTime(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('config_hash', sa.String(length=32), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_runs')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    op.create_table('signals',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=True),
    sa.Column('market', sa.String(length=10), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('setup', sa.String(length=50), nullable=False),
    sa.Column('triggered', sa.Boolean(), nullable=False),
    sa.Column('as_of', UTCDateTime(), nullable=True),
    sa.Column('indicators', sa.JSON(), nullable=False),
    sa.Column('rules', sa.JSON(), nullable=False),
    sa.Column('created_at', UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_signals')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('signals', schema=None) as batch_op:
        batch_op.create_index('ix_signals_ticker_created', ['ticker', 'created_at'], unique=False)

    op.create_table('decisions',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('recommendation_id', sa.String(length=40), nullable=False),
    sa.Column('decision', sa.String(length=10), nullable=False),
    sa.Column('decided_at', UTCDateTime(), nullable=False),
    sa.Column('channel', sa.String(length=12), nullable=False),
    sa.Column('actor', sa.String(length=100), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.CheckConstraint("decision IN ('APPROVED','REJECTED')", name=op.f('ck_decisions_decision')),
    sa.ForeignKeyConstraint(['recommendation_id'], ['recommendations.id'], name=op.f('fk_decisions_recommendation_id_recommendations')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_decisions')),
    sa.UniqueConstraint('recommendation_id', name='uq_decisions_recommendation_id'),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )


def downgrade() -> None:
    op.drop_table('decisions')
    with op.batch_alter_table('signals', schema=None) as batch_op:
        batch_op.drop_index('ix_signals_ticker_created')

    op.drop_table('signals')
    op.drop_table('runs')
    with op.batch_alter_table('recommendations', schema=None) as batch_op:
        batch_op.drop_index('ix_recommendations_status')
        batch_op.drop_index('ix_recommendations_market_created')

    op.drop_table('recommendations')
    with op.batch_alter_table('news_items', schema=None) as batch_op:
        batch_op.drop_index('ix_news_items_ticker_published')

    op.drop_table('news_items')
    with op.batch_alter_table('market_regimes', schema=None) as batch_op:
        batch_op.drop_index('ix_market_regimes_market_created')

    op.drop_table('market_regimes')
    op.drop_table('ipos')
    with op.batch_alter_table('instruments', schema=None) as batch_op:
        batch_op.drop_index('ix_instruments_market')

    op.drop_table('instruments')
    op.drop_table('fx_rates')
    with op.batch_alter_table('events', schema=None) as batch_op:
        batch_op.drop_index('ix_events_type')
        batch_op.drop_index('ix_events_ts')

    op.drop_table('events')
    with op.batch_alter_table('data_fetches', schema=None) as batch_op:
        batch_op.drop_index('ix_data_fetches_ticker_fetched')

    op.drop_table('data_fetches')
