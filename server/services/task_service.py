"""Tasks, subtasks and task dependencies (goals #4-6, and the Gantt chart).

Permissions come from the team that owns the task's project:

* Any member of that team (or an admin) may create, view and edit tasks and
  subtasks: title, description, assignee, start and due dates, status. They may
  also add and remove dependencies between tasks.
* Only the team's lead, an admin or the project's own lead may delete tasks
  and subtasks (``project_service.can_lead_project``; the project lead since
  2026-11-28).
* Anyone else gets ``TaskNotFound``/``SubtaskNotFound``, never a 403, so ids
  cannot be probed -- the same rule as teams and projects.

An assignee must be a member of the owning team. When someone leaves a team
their tasks there are unassigned (``team_service.remove_member``).

Dependencies ("B cannot start until A is done") link two tasks in the same
project and may never form a loop: a loop has no valid order, so a Gantt
chart could not draw it.

Two people editing the same task or subtask don't silently overwrite each
other: each save may say which ``version`` it started from, and is refused
(``TaskChanged``/``SubtaskChanged``) if someone else saved in between. Decided
2026-10-26; before, the last save simply won. Saves that don't send a version
(quick status ticks, older clients) are applied as before.

A completed project is read-only: its tasks, subtasks and dependencies can be
viewed but not created, changed or deleted (``ProjectCompleted``) until the
team's lead or an admin reopens it. Decided 2026-10-26; before, finished
projects quietly kept accepting new work.

A task's completion slider (``percent_complete``, 0-100) and its status are
linked (decided 2026-11-28; ``shared.statuses``): setting either one sets the
other, and a change that sends both must agree (``ProgressDisagreesWithStatus``).
"""

from collections import deque
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import selectinload

from server.models.project import Project
from server.models.subtask import Subtask
from server.models.task import Task
from server.models.team import Team
from server.models.user import User
from server.services import project_service
from shared.date_rules import DEFAULT_DUE_TIME
from shared.statuses import (
    ProjectStatus,
    TaskStatus,
    percent_for_status,
    status_for_percent,
)


def utcnow() -> datetime:
    """The current time as naive UTC, the form ``Task.completed_at`` stores."""
    return datetime.now(UTC).replace(tzinfo=None)


def due_moment(due_at: datetime | None, due_date: date | None) -> datetime | None:
    """The exact deadline to store (naive UTC), from what the client sent.

    ``due_at`` (time-zone aware) when given. A client that sent only a date
    -- an older one, or a script -- gets 11:59 PM that day in the host
    computer's time zone, the best guess at whose day it is.
    """
    if due_at is not None:
        return due_at.astimezone(UTC).replace(tzinfo=None)
    if due_date is None:
        return None
    local_end_of_day = datetime.combine(due_date, DEFAULT_DUE_TIME).astimezone()
    return local_end_of_day.astimezone(UTC).replace(tzinfo=None)


def _set_due_moment(item: Task | Subtask, changes: dict[str, Any]) -> None:
    """Turn a PATCH's ``due_at`` / ``due_date`` into the stored pair.

    The schema has already made ``due_date`` the date of ``due_at`` when that
    was sent; a lone ``due_date`` gets its default time here -- unless it is
    the date already stored, which an older client (one that knows nothing
    of times) sends back with every save: then the time someone picked stays.
    """
    if "due_at" in changes:
        changes["due_at"] = due_moment(changes["due_at"], changes.get("due_date"))
    elif "due_date" in changes:
        if changes["due_date"] == item.due_date and item.due_at is not None:
            return
        changes["due_at"] = due_moment(None, changes["due_date"])


class TaskNotFound(Exception):
    """No such task, or the caller may not see the team that owns it."""


class SubtaskNotFound(Exception):
    """No such subtask, or the caller may not see the team that owns it."""


class AssigneeNotOnTeam(Exception):
    """The proposed assignee is not a member of the owning team (or does not exist)."""


class StartAfterDue(Exception):
    """The change would leave the start date after the due date."""


class DependencyNotInProject(Exception):
    """The other task does not exist, or is in a different project."""


class DependencyCycle(Exception):
    """The link would make a task (directly or indirectly) wait on itself."""


class DependencyNotFound(Exception):
    """The task does not depend on that other task."""


class TaskChanged(Exception):
    """Someone else saved the task after the version this edit started from."""


class SubtaskChanged(Exception):
    """Someone else saved the subtask after the version this edit started from."""


class ProgressDisagreesWithStatus(Exception):
    """A change sent both a slider value and a status, and they mean different
    things (e.g. done at 40 %)."""


def _check_version(item: Task | Subtask, changes: dict[str, Any], error: type[Exception]) -> None:
    """Take the version the edit started from out of ``changes`` (it isn't a
    field to set) and refuse the edit if the item has been saved since."""
    expected = changes.pop("version", None)
    if expected is not None and expected != item.version:
        raise error(item.id)


class ProjectCompleted(Exception):
    """The project is completed, so its work can't be changed until it is reopened."""


def _require_open(project: Project) -> None:
    """Refuse changes to the work in a completed project."""
    if project.status == ProjectStatus.COMPLETED:
        raise ProjectCompleted(project.id)


def _task_query():
    """Tasks with everything the response builders read, loaded up front."""
    return (
        select(Task)
        .options(
            selectinload(Task.assignee).selectinload(User.role),
            selectinload(Task.subtasks).selectinload(Subtask.assignee).selectinload(User.role),
            selectinload(Task.project),
            selectinload(Task.depends_on),
        )
        .execution_options(populate_existing=True)
    )


def _check_assignee(team: Team, assignee_id: int | None) -> None:
    """Allow ``None`` (unassigned) or a member of ``team``.

    An id that matches no user at all gets the same error as a non-member, so
    the response cannot be used to discover which user ids exist.
    """
    if assignee_id is not None and not any(m.id == assignee_id for m in team.members):
        raise AssigneeNotOnTeam(assignee_id)


def _check_dates(item: Task | Subtask, changes: dict[str, Any]) -> None:
    """Refuse a PATCH that would put the start after the due date.

    Only one end may be sent, so compare with the stored value of the other.
    """
    start: date | None = changes.get("start_date", item.start_date)
    due: date | None = changes.get("due_date", item.due_date)
    if start is not None and due is not None and start > due:
        raise StartAfterDue(item.id)


def _apply_status(task: Task, status: TaskStatus) -> None:
    """Set the status, keeping ``completed_at`` in step with it.

    Re-saving "done" on a task that is already done keeps the original time:
    otherwise an unrelated edit would make old work look freshly finished.
    """
    if status == TaskStatus.DONE and task.status != TaskStatus.DONE:
        task.completed_at = utcnow()
    elif status != TaskStatus.DONE:
        task.completed_at = None
    task.status = status


def _apply_progress(task: Task, status: TaskStatus | None, percent: int | None) -> None:
    """Set the status and/or the completion slider, keeping the two linked.

    A slider value decides the status (0 to do, 1-99 in progress, 100 done).
    A status on its own moves the slider (``percent_for_status``). ``None``
    means "not sent"; with neither sent nothing changes.
    """
    if percent is not None:
        implied = status_for_percent(percent)
        if status is not None and status != implied:
            raise ProgressDisagreesWithStatus(task.id)
        task.percent_complete = percent
        _apply_status(task, implied)
    elif status is not None:
        task.percent_complete = percent_for_status(status, task.percent_complete)
        _apply_status(task, status)


def _reload_task(db: OrmSession, task_id: int) -> Task:
    """The task as just committed, with everything the response needs loaded."""
    task = db.scalar(_task_query().where(Task.id == task_id))
    if task is None:  # pragma: no cover - the caller just committed this row
        raise TaskNotFound(task_id)
    return task


def get_visible_task(db: OrmSession, task_id: int, user: User) -> tuple[Task, Team]:
    """Return the task and its team if ``user`` may see them, else TaskNotFound."""
    task = db.scalar(_task_query().where(Task.id == task_id))
    if task is None:
        raise TaskNotFound(task_id)
    try:
        _, team = project_service.get_visible_project(db, task.project_id, user)
    except project_service.ProjectNotFound:
        raise TaskNotFound(task_id) from None
    return task, team


def load_project_tasks(db: OrmSession, project_id: int) -> list[Task]:
    """Every task in the project, with subtasks, assignees and dependencies loaded.

    No permission check: callers check the project first (``gantt_service``).
    """
    return list(db.scalars(_task_query().where(Task.project_id == project_id).order_by(Task.id)))


# ---------------------------------------------------------------------- tasks


def create_task(
    db: OrmSession,
    project_id: int,
    actor: User,
    *,
    title: str,
    description: str | None,
    assignee_id: int | None,
    start_date: date | None,
    due_date: date | None,
    status: TaskStatus | None,
    due_at: datetime | None = None,
    percent_complete: int | None = None,
) -> Task:
    """Create a task in a project the actor can see. The assignee must be on the team.

    ``due_at`` is the exact deadline (aware); ``due_date`` is its date in the
    sender's zone, or the only thing sent (see ``due_moment``). ``status`` and
    ``percent_complete`` are None when not sent; with neither, the task starts
    to do at 0 %.
    """
    project, team = project_service.get_visible_project(db, project_id, actor)
    _require_open(project)
    _check_assignee(team, assignee_id)

    task = Task(
        project_id=project.id,
        title=title,
        description=description,
        assignee_id=assignee_id,
        start_date=start_date,
        due_date=due_date,
        due_at=due_moment(due_at, due_date),
        status=TaskStatus.TODO,
        percent_complete=0,
    )
    _apply_progress(task, status, percent_complete)
    db.add(task)
    db.commit()
    return _reload_task(db, task.id)


def list_tasks(
    db: OrmSession,
    project_id: int,
    actor: User,
    *,
    status: TaskStatus | None = None,
    assignee_id: int | None = None,
) -> list[Task]:
    """The project's tasks, soonest due first; tasks with no due date last."""
    project, _ = project_service.get_visible_project(db, project_id, actor)
    stmt = (
        _task_query()
        .where(Task.project_id == project.id)
        .order_by(Task.due_date.is_(None), Task.due_date, Task.due_at, Task.id)
    )
    if status is not None:
        stmt = stmt.where(Task.status == status)
    if assignee_id is not None:
        stmt = stmt.where(Task.assignee_id == assignee_id)
    return list(db.scalars(stmt))


def update_task(db: OrmSession, task_id: int, actor: User, changes: dict[str, Any]) -> Task:
    """Apply ``changes`` (only the fields the client sent) to the task."""
    task, team = get_visible_task(db, task_id, actor)
    _require_open(task.project)
    _check_version(task, changes, TaskChanged)

    if "assignee_id" in changes:
        _check_assignee(team, changes["assignee_id"])
    _check_dates(task, changes)
    _set_due_moment(task, changes)

    _apply_progress(task, changes.pop("status", None), changes.pop("percent_complete", None))
    for field, value in changes.items():
        setattr(task, field, value)
    # Every request that changes data holds the database's write lock from its
    # first read (server/db/session.py), so the check above and this bump
    # can't interleave with another save.
    task.version += 1
    db.commit()
    return _reload_task(db, task.id)


def delete_task(db: OrmSession, task_id: int, actor: User) -> None:
    """Delete a task, its subtasks and its dependency links. Team lead, admin or
    project lead only."""
    task, team = get_visible_task(db, task_id, actor)
    if not project_service.can_lead_project(task.project, team, actor):
        raise project_service.NotProjectLead(task.project_id)
    _require_open(task.project)
    db.delete(task)
    db.commit()


# --------------------------------------------------------------- dependencies


def _reaches(start: Task, target_id: int) -> bool:
    """True if ``start`` already waits on ``target_id``, directly or through other tasks."""
    seen: set[int] = set()
    queue = deque([start])
    while queue:
        current = queue.popleft()
        if current.id == target_id:
            return True
        if current.id in seen:
            continue
        seen.add(current.id)
        queue.extend(current.depends_on)
    return False


def add_dependency(db: OrmSession, task_id: int, actor: User, *, depends_on_id: int) -> Task:
    """Make ``task_id`` wait on ``depends_on_id``. Adding a link that exists is a no-op.

    Refused if the other task is not in the same project, or if the link would
    close a loop (including a task waiting on itself).
    """
    task, _ = get_visible_task(db, task_id, actor)
    _require_open(task.project)

    other = db.get(Task, depends_on_id)
    if other is None or other.project_id != task.project_id:
        raise DependencyNotInProject(depends_on_id)
    if any(existing.id == other.id for existing in task.depends_on):
        return task
    # Adding task -> other closes a loop exactly when other already reaches task.
    if _reaches(other, task.id):
        raise DependencyCycle(task.id)

    task.depends_on.append(other)
    try:
        db.commit()
    except IntegrityError:
        # Two simultaneous adds of the same link: the primary key lets one through.
        db.rollback()
    return _reload_task(db, task_id)


def remove_dependency(db: OrmSession, task_id: int, actor: User, *, depends_on_id: int) -> Task:
    """Remove the link "``task_id`` waits on ``depends_on_id``"."""
    task, _ = get_visible_task(db, task_id, actor)
    _require_open(task.project)
    link = next((other for other in task.depends_on if other.id == depends_on_id), None)
    if link is None:
        raise DependencyNotFound(depends_on_id)
    task.depends_on.remove(link)
    db.commit()
    return _reload_task(db, task_id)


# ------------------------------------------------------------------- subtasks


def _get_visible_subtask(db: OrmSession, subtask_id: int, user: User) -> tuple[Subtask, Team]:
    """Return the subtask and its team if ``user`` may see them, else SubtaskNotFound."""
    subtask = db.get(Subtask, subtask_id)
    if subtask is None:
        raise SubtaskNotFound(subtask_id)
    try:
        _, team = get_visible_task(db, subtask.task_id, user)
    except TaskNotFound:
        raise SubtaskNotFound(subtask_id) from None
    return subtask, team


def create_subtask(
    db: OrmSession,
    task_id: int,
    actor: User,
    *,
    title: str,
    assignee_id: int | None,
    start_date: date | None,
    due_date: date | None,
    status: TaskStatus,
    due_at: datetime | None = None,
) -> Task:
    """Add a subtask. Returns the parent task, so the client sees the new progress.

    ``due_at`` / ``due_date`` work as in ``create_task``.
    """
    task, team = get_visible_task(db, task_id, actor)
    _require_open(task.project)
    _check_assignee(team, assignee_id)

    db.add(
        Subtask(
            task_id=task.id,
            title=title,
            assignee_id=assignee_id,
            start_date=start_date,
            due_date=due_date,
            due_at=due_moment(due_at, due_date),
            status=status,
        )
    )
    db.commit()
    return _reload_task(db, task.id)


def update_subtask(db: OrmSession, subtask_id: int, actor: User, changes: dict[str, Any]) -> Task:
    """Apply ``changes`` to the subtask. Returns the parent task."""
    subtask, team = _get_visible_subtask(db, subtask_id, actor)
    _require_open(subtask.task.project)
    _check_version(subtask, changes, SubtaskChanged)

    if "assignee_id" in changes:
        _check_assignee(team, changes["assignee_id"])
    _check_dates(subtask, changes)
    _set_due_moment(subtask, changes)

    for field, value in changes.items():
        setattr(subtask, field, value)
    subtask.version += 1
    db.commit()
    return _reload_task(db, subtask.task_id)


def delete_subtask(db: OrmSession, subtask_id: int, actor: User) -> None:
    """Delete a subtask. Team lead, admin or project lead only."""
    subtask, team = _get_visible_subtask(db, subtask_id, actor)
    if not project_service.can_lead_project(subtask.task.project, team, actor):
        raise project_service.NotProjectLead(subtask.task.project_id)
    _require_open(subtask.task.project)
    db.delete(subtask)
    db.commit()
