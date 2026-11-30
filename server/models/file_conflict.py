"""The ``file_conflicts`` table: pushes waiting for a lead to choose (2026-11-28).

When someone pushes project files and a file they changed was also changed on
the server since they last pulled, nothing is overwritten: their commits are
kept aside in the project's repository (``refs/kairos/conflicts/<commit>``)
and a row here waits for the team's lead, the project's lead or an admin to
choose, file by file, which version to keep (``conflict_service``).
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from server.models.base import Base


class FileConflict(Base):
    """One parked push and, once a lead has chosen, how it ended."""

    __tablename__ = "file_conflicts"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    submitted_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    #: The commit that was pushed (kept in the repository under a helper ref).
    incoming_commit: Mapped[str] = mapped_column(String(64))
    #: Where the server's ``main`` was when the push arrived.
    main_at_submit: Mapped[str] = mapped_column(String(64))
    #: JSON list of the conflicting paths at the time, for listings. The
    #: current list is always worked out again when a lead opens it.
    file_paths: Mapped[str] = mapped_column(Text, default="[]")
    #: A ``shared.statuses.ConflictStatus`` value.
    status: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    #: Naive UTC.
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    #: The commit the resolution made on ``main``.
    result_commit: Mapped[str | None] = mapped_column(String(64))

    project: Mapped["Project"] = relationship(back_populates="file_conflicts")  # noqa: F821
    submitted_by: Mapped["User"] = relationship(foreign_keys=[submitted_by_id])  # noqa: F821
    resolved_by: Mapped["User | None"] = relationship(foreign_keys=[resolved_by_id])  # noqa: F821
