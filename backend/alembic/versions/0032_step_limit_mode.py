"""Step limit: user_preferences.step_limit_mode

2026-12-15. What a task does when it reaches its step limit: "ask" (default: EVA pauses and asks whether to continue) or "keep_going"
(EVA carries on without asking, up to a safety ceiling of tool calls per task, then asks as usual).

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-15

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0032'
down_revision: Union[str, None] = '0031'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('step_limit_mode', sa.String(), nullable=False, server_default='ask')
        )


def downgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.drop_column('step_limit_mode')
