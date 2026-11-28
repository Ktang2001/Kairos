"""The ``projects`` table: a body of work owned by one team (context.md goals 4-7)."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from server.models.base import Base


class Project(Base):
    """A body of work owned by one team. Holds tasks; see ``shared.statuses``.

    Deleting a team checks it (``TeamHasProjects``).
    """

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    name: Mapped[str]
    description: Mapped[str | None]
    #: A ``shared.statuses.ProjectStatus`` value.
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    #: The project's own lead (decided 2026-11-28): a member of the team,
    #: chosen by the team's lead or an admin, who runs this one project like a
    #: team lead -- rename it, complete or reopen it, delete its tasks and
    #: subtasks, resolve its file conflicts -- but cannot delete it or choose a
    #: different project lead (``project_service``). Cleared when they leave
    #: the team (``team_service._unassign_team_work``).
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    #: Names the project's file repository on the server
    #: (``project_files_service.repo_path``). Random rather than the id, so a
    #: project created after another was deleted -- SQLite can hand out the
    #: same id again -- never picks up the old project's files.
    files_id: Mapped[str] = mapped_column(String(32), unique=True, default=lambda: uuid4().hex)

    team: Mapped["Team"] = relationship()  # noqa: F821
    lead: Mapped["User | None"] = relationship()  # noqa: F821

    #: ``delete-orphan``: deleting a project deletes its tasks (and, through
    #: ``Task.subtasks``, their subtasks). SQLite does not enforce foreign
    #: keys here, so without this the tasks would be left pointing at nothing.
    tasks: Mapped[list["Task"]] = relationship(  # noqa: F821
        back_populates="project", cascade="all, delete-orphan", order_by="Task.id"
    )
    #: Parked pushes. Go with the project; its repository stays on disk.
    file_conflicts: Mapped[list["FileConflict"]] = relationship(  # noqa: F821
        back_populates="project", cascade="all, delete-orphan"
    )
