"""fundamentals cache

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from aldef.core.schema import UTCDateTime  # noqa: F401


revision: str = '0005'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('fundamentals',
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('market', sa.String(length=10), nullable=False),
    sa.Column('sector', sa.String(length=100), nullable=True),
    sa.Column('provider', sa.String(length=30), nullable=False),
    sa.Column('fetched_at', UTCDateTime(), nullable=False),
    sa.Column('data', sa.JSON(), nullable=False),
    sa.PrimaryKeyConstraint('ticker', name=op.f('pk_fundamentals')),
    mysql_charset='utf8mb4',
    mysql_collate='utf8mb4_unicode_ci',
    mysql_engine='InnoDB'
    )
    with op.batch_alter_table('fundamentals', schema=None) as batch_op:
        batch_op.create_index('ix_fundamentals_market_sector', ['market', 'sector'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('fundamentals', schema=None) as batch_op:
        batch_op.drop_index('ix_fundamentals_market_sector')

    op.drop_table('fundamentals')
