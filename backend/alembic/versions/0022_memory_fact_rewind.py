"""Rewind: user_preferences.memory_fact_rewind_choice and where a memory fact was learned

2026-11-27 (TR-08). A rewind removes turns; the memory facts those turns taught EVA are the user's to keep or delete.

* user_preferences.memory_fact_rewind_choice -- "ask" (default: the rewind dialog asks every time), "delete" or "keep"
  ("always do this", changeable in settings).
* user_memory_facts.source_conversation_id / source_execution_id -- where a fact was learned, so the dialog can list the facts
  of the turns being removed. Null for a fact entered by hand and for facts from before this migration. (agent_memory_entries
  already has both columns.)


Revision ID: 0022
Revises: 0021
Create Date: 2026-11-27

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0022'
down_revision: Union[str, None] = '0021'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('memory_fact_rewind_choice', sa.String(), nullable=False, server_default='ask')
        )
    with op.batch_alter_table('user_memory_facts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('source_conversation_id', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('source_execution_id', sa.String(), nullable=True))
        batch_op.create_index('ix_user_memory_facts_source_conversation_id', ['source_conversation_id'])


def downgrade() -> None:
    with op.batch_alter_table('user_memory_facts', schema=None) as batch_op:
        batch_op.drop_index('ix_user_memory_facts_source_conversation_id')
        batch_op.drop_column('source_execution_id')
        batch_op.drop_column('source_conversation_id')
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.drop_column('memory_fact_rewind_choice')
