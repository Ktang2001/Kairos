"""project files

Adds what the project file feature needs (server/services/project_files_service.py):

* ``projects.files_id``: a random name for each project's file repository on
  the server, given to every existing project here. Random rather than the
  project id, because SQLite can reuse a deleted project's id.
* ``file_conflicts``: pushes waiting for a lead to choose which version of a
  file to keep (server/models/file_conflict.py).

Written by hand. Batch mode for ``projects``, like the other migrations that
change an existing SQLite table.

Revision ID: cbb4541bfb5e
Revises: b56005f06a10
Create Date: 2026-11-28 15:20:00.000000

"""

from collections.abc import Sequence
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "cbb4541bfb5e"
down_revision: str | None = "b56005f06a10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(sa.Column("files_id", sa.String(length=32), nullable=True))
    bind = op.get_bind()
    for (project_id,) in bind.execute(sa.text("select id from projects")).all():
        bind.execute(
            sa.text("update projects set files_id = :f where id = :id"),
            {"f": uuid4().hex, "id": project_id},
        )
    with op.batch_alter_table("projects") as batch_op:
        batch_op.alter_column("files_id", existing_type=sa.String(length=32), nullable=False)
        batch_op.create_unique_constraint("uq_projects_files_id", ["files_id"])

    op.create_table(
        "file_conflicts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("submitted_by_id", sa.Integer(), nullable=False),
        sa.Column("incoming_commit", sa.String(length=64), nullable=False),
        sa.Column("main_at_submit", sa.String(length=64), nullable=False),
        sa.Column("file_paths", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("resolved_by_id", sa.Integer(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("result_commit", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["submitted_by_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["resolved_by_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_file_conflicts_project_id"), "file_conflicts", ["project_id"], unique=False
    )
    op.create_index(
        op.f("ix_file_conflicts_submitted_by_id"),
        "file_conflicts",
        ["submitted_by_id"],
        unique=False,
    )
    op.create_index(op.f("ix_file_conflicts_status"), "file_conflicts", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_file_conflicts_status"), table_name="file_conflicts")
    op.drop_index(op.f("ix_file_conflicts_submitted_by_id"), table_name="file_conflicts")
    op.drop_index(op.f("ix_file_conflicts_project_id"), table_name="file_conflicts")
    op.drop_table("file_conflicts")
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_constraint("uq_projects_files_id", type_="unique")
        batch_op.drop_column("files_id")
