"""Script-mode daemons: daemon_configs.execution_mode / script_name, and daemon_scripts

2026-11-30 (P-05a). A daemon can run a saved script instead of asking a model: `execution_mode` is "agent" (the default, every
existing row) or "script", and `script_name` names the script. `daemon_scripts` records each saved script with the hash of the
content that was saved through script_save / POST /daemon-scripts, so a run can refuse a file changed behind that path.

Revision ID: 0026
Revises: 0025
Create Date: 2026-11-30

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0026'
down_revision: Union[str, None] = '0025'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('daemon_configs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('execution_mode', sa.String(), nullable=False, server_default='agent'))
        batch_op.add_column(sa.Column('script_name', sa.String(), nullable=True))
    op.create_table(
        'daemon_scripts',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('size_bytes', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('sha256', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'name', name='uq_daemon_script_user_name'),
    )
    op.create_index('ix_daemon_scripts_user_id', 'daemon_scripts', ['user_id'])


def downgrade() -> None:
    op.drop_index('ix_daemon_scripts_user_id', table_name='daemon_scripts')
    op.drop_table('daemon_scripts')
    with op.batch_alter_table('daemon_configs', schema=None) as batch_op:
        batch_op.drop_column('script_name')
        batch_op.drop_column('execution_mode')
