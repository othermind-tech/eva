"""Conversation delete: user_preferences.attachment_delete_choice

2026-11-29 (DB-05). Deleting a conversation leaves the files it uploaded in the user's library. The delete dialog lets the user
choose, and this is the "always do this" answer: "ask" (default: the dialog asks every time; with no answer the files are kept),
"delete" (library files only that conversation uses are deleted with it) or "keep".

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-29

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0024'
down_revision: Union[str, None] = '0023'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('attachment_delete_choice', sa.String(), nullable=False, server_default='ask')
        )


def downgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.drop_column('attachment_delete_choice')
