"""Protected paths -- user_preferences.protected_paths

2026-11-18. The user's own list of files and folders the file tools ask about before touching (S-13). A JSON list of
pattern strings; the built-in list lives in code. Existing users get an empty list.


Revision ID: 0021
Revises: 0020
Create Date: 2026-11-18

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0021'
down_revision: Union[str, None] = '0020'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('protected_paths', sa.JSON(), nullable=False, server_default='[]')
        )


def downgrade() -> None:
    with op.batch_alter_table('user_preferences', schema=None) as batch_op:
        batch_op.drop_column('protected_paths')
