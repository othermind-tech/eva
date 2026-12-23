"""Policy approval -- user_preferences.policy_approval_mode and the project_policy_proposals table

2026-11-17. A change to a project's policies.eva (the rules injected into every prompt of the project) now needs the
user's approval by default, whoever makes it: the agent in a turn, the post-turn updater, or a daemon.

* user_preferences.policy_approval_mode -- "always_ask" (default, existing users included), "per_conversation",
  "auto". Same values as tool_approval_mode.
* project_policy_proposals -- a change made while the setting asks first (post-turn updater, daemon) waits here for
  the user's decision; it expires after expires_at and is then never applied.


Revision ID: 0020
Revises: 0019
Create Date: 2026-11-17

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0020'
down_revision: Union[str, None] = '0019'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('policy_approval_mode', sa.String(), nullable=False, server_default='always_ask')
        )

    op.create_table(
        'project_policy_proposals',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('project_id', sa.String(), nullable=False),
        sa.Column('conversation_id', sa.String(), nullable=True),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column('instruction', sa.JSON(), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_project_policy_proposals_user_id', 'project_policy_proposals', ['user_id'])
    op.create_index('ix_project_policy_proposals_project_id', 'project_policy_proposals', ['project_id'])
    op.create_index('ix_project_policy_proposals_status', 'project_policy_proposals', ['status'])


def downgrade() -> None:
    op.drop_index('ix_project_policy_proposals_status', table_name='project_policy_proposals')
    op.drop_index('ix_project_policy_proposals_project_id', table_name='project_policy_proposals')
    op.drop_index('ix_project_policy_proposals_user_id', table_name='project_policy_proposals')
    op.drop_table('project_policy_proposals')
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.drop_column('policy_approval_mode')
