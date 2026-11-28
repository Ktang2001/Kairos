"""project leads

Adds ``projects.lead_id``: the project's own lead, a member of its team who
may run that one project like a team lead (server/services/project_service.py).
Existing projects start with no project lead, so nobody gains any rights on
upgrade.

Written by hand. Batch mode, like b3dc54a36214's ``teams.lead_id``: SQLite
can't add a foreign key to an existing table any other way.

Revision ID: b56005f06a10
Revises: 6a83b3f4fbe4
Create Date: 2026-11-28 14:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b56005f06a10"
down_revision: str | None = "6a83b3f4fbe4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(sa.Column("lead_id", sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f("ix_projects_lead_id"), ["lead_id"], unique=False)
        batch_op.create_foreign_key("fk_projects_lead_id_users", "users", ["lead_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_constraint("fk_projects_lead_id_users", type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_projects_lead_id"))
        batch_op.drop_column("lead_id")
