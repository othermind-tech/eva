"""Messages between a parent and its children -- chat_messages, conversations.message_wakes

2026-12-07 (P-30). Two-way messages between a parent and its children (chats started from its task cards, its background helpers). EVA
carries them: one row per message, from sending to delivery. conversations.message_wakes counts the times messages woke the chat since the
user last wrote in it (the cap on wakes in a row). No foreign keys: rows are deleted with their conversations by the application.


Revision ID: 0030
Revises: 0029
Create Date: 2026-12-07

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0030'
down_revision: Union[str, None] = '0029'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'chat_messages',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('direction', sa.String(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('sender_conversation_id', sa.String(), nullable=False),
        sa.Column('sender_execution_id', sa.String(), nullable=True),
        sa.Column('sender_name', sa.String(), nullable=False),
        sa.Column('receiver_conversation_id', sa.String(), nullable=False),
        sa.Column('receiver_execution_id', sa.String(), nullable=True),
        sa.Column('receiver_name', sa.String(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('paths', sa.Text(), nullable=True),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('delivered_how', sa.String(), nullable=True),
        sa.Column('delivered_execution_id', sa.String(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_chat_messages_user_id', 'chat_messages', ['user_id'])
    op.create_index('ix_chat_messages_status', 'chat_messages', ['status'])
    op.create_index('ix_chat_messages_receiver', 'chat_messages', ['receiver_conversation_id', 'status'])
    op.create_index('ix_chat_messages_sender', 'chat_messages', ['sender_conversation_id'])
    op.create_index('ix_chat_messages_delivered_execution_id', 'chat_messages', ['delivered_execution_id'])
    with op.batch_alter_table('conversations') as batch:
        batch.add_column(sa.Column('message_wakes', sa.Integer(), nullable=False, server_default='0'))


def downgrade() -> None:
    with op.batch_alter_table('conversations') as batch:
        batch.drop_column('message_wakes')
    op.drop_index('ix_chat_messages_delivered_execution_id', table_name='chat_messages')
    op.drop_index('ix_chat_messages_sender', table_name='chat_messages')
    op.drop_index('ix_chat_messages_receiver', table_name='chat_messages')
    op.drop_index('ix_chat_messages_status', table_name='chat_messages')
    op.drop_index('ix_chat_messages_user_id', table_name='chat_messages')
    op.drop_table('chat_messages')
