"""Request and response shapes for the project routes."""

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from server.schemas.user import UserOut, to_user_out
from shared.statuses import ProjectStatus, TaskStatus
from shared.text_rules import clean_display_text

if TYPE_CHECKING:
    from server.models.project import Project
    from server.models.task import Task

MAX_PROJECT_NAME_LENGTH = 100
MAX_PROJECT_DESCRIPTION_LENGTH = 2000

#: Invisible/control characters stripped before the length check.
CleanText = Annotated[str, BeforeValidator(clean_display_text)]


class ProjectCreate(BaseModel):
    """Body of POST /teams/{team_id}/projects. New projects start ``active``."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: CleanText = Field(min_length=1, max_length=MAX_PROJECT_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_PROJECT_DESCRIPTION_LENGTH)
    #: The project's lead, a member of the team (optional).
    lead_id: int | None = None


class ProjectUpdate(BaseModel):
    """Body of PATCH /projects/{id}. Only the fields sent are changed.

    ``description`` may be sent as null to clear it; ``name`` and ``status``
    may not, since a project always has both. ``lead_id`` null means "no
    project lead"; only the team's lead or an admin may change it.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    name: CleanText | None = Field(default=None, min_length=1, max_length=MAX_PROJECT_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_PROJECT_DESCRIPTION_LENGTH)
    status: ProjectStatus | None = None
    lead_id: int | None = None

    @model_validator(mode="after")
    def required_fields_are_not_null(self) -> "ProjectUpdate":
        for field in ("name", "status"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class StatusCounts(BaseModel):
    """How many tasks are in each status. Also used by the dashboard."""

    todo: int = 0
    in_progress: int = 0
    done: int = 0
    total: int = 0


class ProjectOut(BaseModel):
    id: int
    team_id: int
    name: str
    description: str | None
    status: ProjectStatus
    created_at: datetime
    tasks: StatusCounts
    #: The project's own lead, if it has one (``Project.lead_id``).
    lead: UserOut | None
    #: Project completion: done tasks / all tasks * 100, to one decimal place
    #: (``percent_done``). 0.0 for a project with no tasks.
    percent_complete: float


def percent_done(done: int, total: int) -> float:
    """Done / total * 100, to one decimal place; 0.0 when there is nothing to do.

    The one place a project's completion is worked out: the Projects screen
    (``ProjectOut``) and the dashboard (``ProjectStats``) both use it.
    """
    return round(done / total * 100, 1) if total else 0.0


def count_statuses(tasks: Iterable["Task"]) -> StatusCounts:
    counts = StatusCounts()
    for task in tasks:
        if task.status == TaskStatus.TODO:
            counts.todo += 1
        elif task.status == TaskStatus.IN_PROGRESS:
            counts.in_progress += 1
        elif task.status == TaskStatus.DONE:
            counts.done += 1
        counts.total += 1
    return counts


def to_project_out(project: "Project") -> ProjectOut:
    counts = count_statuses(project.tasks)
    return ProjectOut(
        id=project.id,
        team_id=project.team_id,
        name=project.name,
        description=project.description,
        status=ProjectStatus(project.status),
        created_at=project.created_at,
        tasks=counts,
        lead=to_user_out(project.lead) if project.lead else None,
        percent_complete=percent_done(counts.done, counts.total),
    )
