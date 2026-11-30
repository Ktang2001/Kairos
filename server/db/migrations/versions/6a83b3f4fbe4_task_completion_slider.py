"""task completion slider

Adds ``tasks.percent_complete`` (0-100), the completion slider the team sets
by hand, linked to the task's status (shared/statuses.py). The Gantt chart now
fills a task's bar to it.

Every existing task starts at the fill its Gantt bar had before this change,
so nothing on anyone's chart moves when they upgrade: done 100, to do 0, and
in progress the share of its subtasks done (50 with no subtasks), kept within
1-99 so it still means "in progress".

Written by hand (one add_column plus the backfill); the downgrade uses batch
mode like the other migrations.

Revision ID: 6a83b3f4fbe4
Revises: c3ae6a91adde
Create Date: 2026-11-28 13:05:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6a83b3f4fbe4"
down_revision: str | None = "c3ae6a91adde"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: What the Gantt chart showed for an in-progress task without subtasks.
IN_PROGRESS_WITHOUT_SUBTASKS = 50


def _old_bar_fill(status: str, subtasks_done: int, subtasks_total: int) -> int:
    """The Gantt bar's fill before the slider (gantt_service.task_progress as it was)."""
    if status == "done":
        return 100
    if status == "todo":
        return 0
    if subtasks_total:
        share = min(99, subtasks_done * 100 // subtasks_total)
    else:
        share = IN_PROGRESS_WITHOUT_SUBTASKS
    return max(1, share)


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("percent_complete", sa.Integer(), server_default="0", nullable=False),
    )
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "select t.id, t.status,"
            " (select count(*) from subtasks s where s.task_id = t.id and s.status = 'done'),"
            " (select count(*) from subtasks s where s.task_id = t.id)"
            " from tasks t"
        )
    ).all()
    for task_id, status, done, total in rows:
        bind.execute(
            sa.text("update tasks set percent_complete = :p where id = :id"),
            {"p": _old_bar_fill(status, done, total), "id": task_id},
        )


def downgrade() -> None:
    # Batch mode: SQLite only gained ALTER TABLE DROP COLUMN in 3.35.
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_column("percent_complete")
