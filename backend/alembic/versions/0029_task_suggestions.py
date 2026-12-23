"""Task suggestions -- task_suggestions

2026-12-06. "Suggest a task" (slice 1 of the project-manager plan): the model offers a piece of work as a card (the suggest_task
tool); the user starts it as a new chat or dismisses it. One row per offer. started_conversation_id is the chat the user started
from it (the link from child to parent). No foreign keys: the card is deleted with its conversation by the application.


Revision ID: 0029
Revises: 0028
Create Date: 2026-12-06

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0029'
down_revision: Union[str, None] = '0028'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'task_suggestions',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('conversation_id', sa.String(), nullable=False),
        sa.Column('execution_id', sa.String(), nullable=True),
        sa.Column('project_id', sa.String(), nullable=True),
        sa.Column('title', sa.String(), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('prompt', sa.Text(), nullable=False),
        sa.Column('fingerprint', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('resolved_by', sa.String(), nullable=True),
        sa.Column('resolution_note', sa.Text(), nullable=True),
        sa.Column('started_conversation_id', sa.String(), nullable=True),
        sa.Column('started_execution_id', sa.String(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_task_suggestions_user_id', 'task_suggestions', ['user_id'])
    op.create_index('ix_task_suggestions_conversation_id', 'task_suggestions', ['conversation_id'])
    op.create_index('ix_task_suggestions_execution_id', 'task_suggestions', ['execution_id'])
    op.create_index('ix_task_suggestions_status', 'task_suggestions', ['status'])
    op.create_index('ix_task_suggestions_started_conversation_id', 'task_suggestions', ['started_conversation_id'])
    op.create_index('ix_task_suggestions_user_status', 'task_suggestions', ['user_id', 'status'])
    op.create_index('ix_task_suggestions_conversation_status', 'task_suggestions', ['conversation_id', 'status'])


def downgrade() -> None:
    op.drop_index('ix_task_suggestions_conversation_status', table_name='task_suggestions')
    op.drop_index('ix_task_suggestions_user_status', table_name='task_suggestions')
    op.drop_index('ix_task_suggestions_started_conversation_id', table_name='task_suggestions')
    op.drop_index('ix_task_suggestions_status', table_name='task_suggestions')
    op.drop_index('ix_task_suggestions_execution_id', table_name='task_suggestions')
    op.drop_index('ix_task_suggestions_conversation_id', table_name='task_suggestions')
    op.drop_index('ix_task_suggestions_user_id', table_name='task_suggestions')
    op.drop_table('task_suggestions')
