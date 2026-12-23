"""Daemon clock schedules -- daemon_configs.schedule_cron, schedule_timezone, last_run_late_seconds, recent_skips

2026-12-06. P-17: a daemon may run at clock times ("every weekday at 09:00") instead of every N seconds. The schedule is a
5-field cron line plus an IANA time zone (saved with the daemon, so it means the same thing tomorrow). A daemon has either an
interval or a schedule. last_run_late_seconds says the last run was a catch-up for a time missed while EVA was closed (and by
how much); recent_skips keeps the last few turns that did not run, with the reason. Existing daemons are unchanged (all four
columns empty).


Revision ID: 0028
Revises: 0027
Create Date: 2026-12-06

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0028'
down_revision: Union[str, None] = '0027'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('daemon_configs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('schedule_cron', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('schedule_timezone', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('last_run_late_seconds', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('recent_skips', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('daemon_configs', schema=None) as batch_op:
        batch_op.drop_column('recent_skips')
        batch_op.drop_column('last_run_late_seconds')
        batch_op.drop_column('schedule_timezone')
        batch_op.drop_column('schedule_cron')
