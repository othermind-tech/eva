"""TR-07 phase 3: drop the old transcript tables (messages, tool_calls, conversation_summaries) when they hold nothing

2026-11-29. The conversation record (core/record) is the only transcript. These three tables were left in place, unwritten and
unread except by the legacy conversion, until every conversation had been converted to a record.

This migration drops them ONLY when they hold no rows (a fresh install, or a database whose conversations the startup step has
already converted and cleaned up). A database that still has rows is left exactly as it is: the gated startup step
(core/record/legacy_startup.py) converts and verifies every conversation, copies the database file to a dated backup, and only
then drops the tables itself. This migration can therefore never run ahead of the conversion.

On SQLite the foreign keys are not enforced and a dangling reference is legal (conversation_attachments.message_id still names
messages.id in the table definition). Elsewhere the constraint is dropped first.

downgrade() recreates the three tables, empty.


Revision ID: 0023
Revises: 0022
Create Date: 2026-11-29

"""
import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0023'
down_revision: Union[str, None] = '0022'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_OLD_TABLES = ("tool_calls", "conversation_summaries", "messages")          # child first


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    present = [t for t in _OLD_TABLES if inspector.has_table(t)]
    if not present:
        return
    rows = sum(bind.execute(sa.text(f'SELECT COUNT(*) FROM "{t}"')).scalar() or 0 for t in present)
    if rows:
        logger.info("0023: the old transcript tables hold %d row(s); left in place for the startup conversion", rows)
        return
    if bind.dialect.name != "sqlite":
        for fk in inspector.get_foreign_keys("conversation_attachments"):
            if fk.get("referred_table") == "messages" and fk.get("name"):
                op.drop_constraint(fk["name"], "conversation_attachments", type_="foreignkey")
    for table in present:
        op.drop_table(table)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("messages"):
        op.create_table(
            'messages',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('conversation_id', sa.String(), nullable=False),
            sa.Column('role', sa.String(), nullable=False),
            sa.Column('content', sa.Text(), nullable=True),
            sa.Column('reasoning', sa.Text(), nullable=True),
            sa.Column('type', sa.String(), nullable=True),
            sa.Column('tool_name', sa.String(), nullable=True),
            sa.Column('tool_args', sa.JSON(), nullable=True),
            sa.Column('tool_result', sa.JSON(), nullable=True),
            sa.Column('finish_reason', sa.String(), nullable=True),
            sa.Column('chunked', sa.Boolean(), nullable=True),
            sa.Column('sequence', sa.Integer(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ),
            sa.PrimaryKeyConstraint('id'),
        )
        with op.batch_alter_table('messages', schema=None) as batch_op:
            batch_op.create_index(batch_op.f('ix_messages_conversation_id'), ['conversation_id'], unique=False)
            batch_op.create_index(batch_op.f('ix_messages_sequence'), ['sequence'], unique=False)
    if not inspector.has_table("tool_calls"):
        op.create_table(
            'tool_calls',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('message_id', sa.String(), nullable=False),
            sa.Column('tool_name', sa.String(), nullable=False),
            sa.Column('arguments', sa.JSON(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(['message_id'], ['messages.id'], ),
            sa.PrimaryKeyConstraint('id'),
        )
        with op.batch_alter_table('tool_calls', schema=None) as batch_op:
            batch_op.create_index(batch_op.f('ix_tool_calls_message_id'), ['message_id'], unique=False)
    if not inspector.has_table("conversation_summaries"):
        op.create_table(
            'conversation_summaries',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('conversation_id', sa.String(), nullable=False),
            sa.Column('summary_text', sa.Text(), nullable=False),
            sa.Column('last_message_id', sa.String(), nullable=False),
            sa.Column('token_estimate', sa.Integer(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ),
            sa.PrimaryKeyConstraint('id'),
        )
        with op.batch_alter_table('conversation_summaries', schema=None) as batch_op:
            batch_op.create_index(batch_op.f('ix_conversation_summaries_conversation_id'), ['conversation_id'], unique=True)
            batch_op.create_index(batch_op.f('ix_conversation_summaries_user_id'), ['user_id'], unique=False)
