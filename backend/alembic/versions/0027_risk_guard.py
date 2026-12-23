"""Risk gate settings -- user_preferences.risk_guard and decision_analyzer

2026-12-01. S-12 / S-18: how strict the per-call risk gate is ("high" asks before a call judged high-risk, the default; "medium" also
before medium; "off" never) and an optional decision model that may raise a call's risk. Existing users get "high" and no analyzer.


Revision ID: 0027
Revises: 0026
Create Date: 2026-12-01

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0027'
down_revision: Union[str, None] = '0026'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.add_column(sa.Column('risk_guard', sa.String(), nullable=False, server_default='high'))
        batch_op.add_column(sa.Column('decision_analyzer', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.drop_column('decision_analyzer')
        batch_op.drop_column('risk_guard')
