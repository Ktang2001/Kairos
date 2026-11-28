"""join meetings and project files

Revision ID: b3c7862cfd3b
Revises: cbb4541bfb5e, e36d129f7870
Create Date: 2026-11-28 16:44:21.303820

Both lines of work started from c3ae6a91adde (task and subtask versions):
meetings and exact due times (25bd26798b16 ... e36d129f7870) on one side, the
completion slider, project leads and project files (6a83b3f4fbe4 ...
cbb4541bfb5e) on the other. They touch different columns and tables, so this
only joins the two into one head; it changes nothing itself.
"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "b3c7862cfd3b"
down_revision: str | Sequence[str] | None = ("cbb4541bfb5e", "e36d129f7870")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
