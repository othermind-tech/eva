"""Expenditure ledger: expenditure_daily

2026-11-29 (DB-03). A permanent per-day summary of what was spent (tokens and USD), so the detailed execution_metrics rows can
be cleaned up (after EVA_METRICS_RETENTION_DAYS, on conversation or daemon delete, and beyond a daemon's newest 50 runs)
without losing the cost history. The kind column ("llm", "tool", "mcp") leaves room for paid tools and MCP servers.

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-29

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0025'
down_revision: Union[str, None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'expenditure_daily',
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('project_id', sa.String(), nullable=False, server_default=''),
        sa.Column('kind', sa.String(), nullable=False, server_default='llm'),
        sa.Column('source', sa.String(), nullable=False, server_default='unknown'),
        sa.Column('item', sa.String(), nullable=False, server_default='unknown'),
        sa.Column('status', sa.String(), nullable=False, server_default='completed'),
        sa.Column('trigger', sa.String(), nullable=False, server_default='conversation'),
        sa.Column('runs', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('cost_usd', sa.Float(), nullable=False, server_default='0'),
        sa.Column('cost_known_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('prompt_tokens', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('completion_tokens', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('reasoning_tokens', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('cached_tokens', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('total_steps', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('duration_ms_total', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('last_completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('user_id', 'day', 'project_id', 'kind', 'source', 'item', 'status', 'trigger'),
    )
    op.create_index('ix_expenditure_daily_user_day', 'expenditure_daily', ['user_id', 'day'])
    # the cost sums filter a user's rows by time; the detailed table had no index for that
    with op.batch_alter_table('execution_metrics', schema=None) as batch_op:
        batch_op.create_index('ix_execution_metrics_user_created', ['user_id', 'created_at'])


def downgrade() -> None:
    with op.batch_alter_table('execution_metrics', schema=None) as batch_op:
        batch_op.drop_index('ix_execution_metrics_user_created')
    op.drop_index('ix_expenditure_daily_user_day', table_name='expenditure_daily')
    op.drop_table('expenditure_daily')
