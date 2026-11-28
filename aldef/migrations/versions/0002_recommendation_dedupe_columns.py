"""recommendation dedupe columns

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from aldef.core.schema import UTCDateTime  # noqa: F401


revision: str = '0002'
down_revision: Union[str, None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('recommendations', schema=None) as batch_op:
        batch_op.add_column(sa.Column('job', sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column('data_as_of', UTCDateTime(), nullable=True))
        batch_op.add_column(sa.Column('total_score', sa.Float(), nullable=True))
        batch_op.create_index('ix_recommendations_dedupe', ['ticker', 'action', 'setup', 'data_as_of'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('recommendations', schema=None) as batch_op:
        batch_op.drop_index('ix_recommendations_dedupe')
        batch_op.drop_column('total_score')
        batch_op.drop_column('data_as_of')
        batch_op.drop_column('job')

