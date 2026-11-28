"""bearish alerts

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from aldef.core.schema import UTCDateTime  # noqa: F401


revision: str = '0006'
down_revision: Union[str, None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('bearish_alerts',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=True),
    sa.Column('market', sa.String(length=10), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('level', sa.String(length=10), nullable=False),
    sa.Column('score', sa.Float(), nullable=True),
    sa.Column('as_of', UTCDateTime(), nullable=True),
    sa.Column('rules', sa.JSON(), nullable=False),
    sa.Column('values', sa.JSON(), nullable=False),
    sa.Column('created_at', UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_bearish_alerts')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('bearish_alerts', schema=None) as batch_op:
        batch_op.create_index('ix_bearish_alerts_ticker_created', ['ticker', 'created_at'], unique=False)
        batch_op.create_index('ix_bearish_alerts_created', ['created_at'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('bearish_alerts', schema=None) as batch_op:
        batch_op.drop_index('ix_bearish_alerts_created')
        batch_op.drop_index('ix_bearish_alerts_ticker_created')

    op.drop_table('bearish_alerts')
