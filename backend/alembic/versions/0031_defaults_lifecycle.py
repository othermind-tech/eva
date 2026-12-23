"""EVA's defaults lifecycle -- subagent_configs.enabled, mcp_configs.is_default

2026-12-08 (ORG-01). Defaults ship as one pack and are read-only; a user may turn a default agent off (and choose its model, provider and
step limit) without copying it, so an agent has an on/off switch of its own. A default MCP is marked as one, so the API can keep it
read-only (only its on/off switch may change). What each user did with the defaults (deleted, the settings they chose) is kept in a small
per-user registry file, not here (core/defaults/state.py).


Revision ID: 0031
Revises: 0030
Create Date: 2026-12-08

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0031'
down_revision: Union[str, None] = '0030'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('subagent_configs') as batch:
        batch.add_column(sa.Column('enabled', sa.Boolean(), nullable=False, server_default='1'))
    with op.batch_alter_table('mcp_configs') as batch:
        batch.add_column(sa.Column('is_default', sa.Boolean(), nullable=False, server_default='0'))


def downgrade() -> None:
    with op.batch_alter_table('mcp_configs') as batch:
        batch.drop_column('is_default')
    with op.batch_alter_table('subagent_configs') as batch:
        batch.drop_column('enabled')
