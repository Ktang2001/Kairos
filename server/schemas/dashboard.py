"""Response shape of GET /dashboard (context.md goal #7)."""

from datetime import date, datetime

from pydantic import BaseModel, Field

from server.schemas.meeting import MeetingOut
from server.schemas.project import StatusCounts
from server.schemas.user import UserOut
from shared.statuses import ProjectStatus, TaskStatus


class TaskBrief(BaseModel):
    """Just enough of a task to show in a "coming up" list and link to it."""

    id: int
    title: str
    project_id: int
    project_name: str
    status: TaskStatus
    due_date: date | None
    #: The exact deadline, in UTC.
    due_at: datetime | None = None


class SubtaskBrief(BaseModel):
    """Just enough of a subtask to show in a "coming up" list: what, in which
    task and project, and when."""

    id: int
    title: str
    task_id: int
    task_title: str
    project_id: int
    project_name: str
    status: TaskStatus
    due_date: date | None
    #: The exact deadline, in UTC.
    due_at: datetime | None = None


class WeekCount(BaseModel):
    """How many tasks were marked done in one 7-day stretch."""

    #: The stretch's last day (UTC): it covers the 7 days up to and including it.
    ends: date
    done: int


class Overview(BaseModel):
    """Totals across every team the viewer can see."""

    teams: int
    active_projects: int
    completed_projects: int
    tasks: StatusCounts
    #: Not done, and the due date is before today.
    overdue: int
    #: Not done, and due between today and ``DUE_SOON_DAYS`` from today, inclusive.
    due_soon: int
    #: Not done, and nobody is assigned.
    unassigned_open: int
    #: Marked done within the last ``RECENT_DAYS`` days.
    completed_recently: int
    #: Meetings the viewer can see that aren't cancelled or over.
    upcoming_meetings: int
    #: Every subtask in the visible projects, by status.
    subtasks: StatusCounts = Field(default_factory=StatusCounts)
    #: Done tasks / all tasks * 100, to one decimal place; 0.0 with no tasks.
    percent_complete: float = 0.0
    #: Done tasks that had a deadline, split by whether they were marked done by
    #: it. Done tasks without a deadline count in neither.
    completed_on_time: int = 0
    completed_late: int = 0
    #: Tasks marked done in each of the last ``TREND_WEEKS`` 7-day stretches,
    #: oldest first; the last one ends now (it equals ``completed_recently``).
    completed_by_week: list[WeekCount] = Field(default_factory=list)


class MyWork(BaseModel):
    """The viewer's own open tasks, and the open subtasks assigned to them.

    A subtask can be assigned to someone other than its task's assignee, so
    both are counted: without the subtask figures, work assigned only as a
    subtask appeared nowhere on the dashboard.
    """

    open: int
    in_progress: int
    overdue: int
    due_soon: int
    #: The viewer's open tasks with a due date, soonest first (overdue first).
    upcoming: list[TaskBrief]
    subtasks_open: int
    subtasks_overdue: int
    subtasks_due_soon: int
    #: The viewer's open subtasks with a due date, soonest first (overdue first).
    upcoming_subtasks: list[SubtaskBrief]


class ProjectStats(BaseModel):
    id: int
    name: str
    team_id: int
    team_name: str
    status: ProjectStatus
    tasks: StatusCounts
    #: Done / total * 100, to one decimal place. 0.0 for a project with no tasks.
    percent_complete: float
    overdue: int
    #: The project's subtasks, by status.
    subtasks: StatusCounts = Field(default_factory=StatusCounts)
    #: Open, not overdue, and due within ``due_soon_days``.
    due_soon: int = 0
    #: Marked done within ``recent_days``.
    completed_recently: int = 0
    #: Open with nobody assigned.
    unassigned_open: int = 0


class Workload(BaseModel):
    """One person's open tasks (and open subtasks) across the teams the viewer can see."""

    user: UserOut
    open: int
    overdue: int
    open_subtasks: int


class DashboardOut(BaseModel):
    #: The date every "overdue"/"due soon" figure was measured against: the
    #: hosting computer's local date, so clients can show it.
    today: date
    due_soon_days: int
    recent_days: int
    overview: Overview
    my_work: MyWork
    projects: list[ProjectStats]
    workload: list[Workload]
    #: The next ``MEETINGS_LIMIT`` of those meetings, soonest first (one that
    #: is under way comes first), for the Meetings list and the calendar.
    meetings: list[MeetingOut]
