"""Status values shared by the FastAPI backend and the Qt client.

``StrEnum`` so each member *is* its string value: it is stored in the database
as plain text ("todo", "done", ...), serialises to JSON as that text, and
Pydantic rejects anything that is not one of the listed values.
"""

from enum import StrEnum


class TaskStatus(StrEnum):
    """Where a task or subtask is. Fixed on purpose: every dashboard number is
    a count of one of these, so a free-text status would make them ambiguous.
    """

    TODO = "todo"
    IN_PROGRESS = "in_progress"
    DONE = "done"


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"


#: Labels for display in the Qt client.
TASK_STATUS_DISPLAY_NAMES: dict[TaskStatus, str] = {
    TaskStatus.TODO: "To do",
    TaskStatus.IN_PROGRESS: "In progress",
    TaskStatus.DONE: "Done",
}


# ------------------------------------------------------- task completion slider
#
# Decided 2026-11-28: a task's completion slider (0-100 %) and its status are
# linked, so the two can never disagree: 0 % is To do, 1-99 % is In progress
# and 100 % is Done. Moving one moves the other. The server applies this rule
# (server/services/task_service.py); the client uses the same functions only
# to keep its form in step while the user drags the slider.

#: Where the slider lands when a task is moved to In progress from 0 % or 100 %.
IN_PROGRESS_PERCENT = 50


def status_for_percent(percent: int) -> TaskStatus:
    """The status a slider value means: 0 to do, 100 done, anything between in progress."""
    if percent <= 0:
        return TaskStatus.TODO
    if percent >= 100:
        return TaskStatus.DONE
    return TaskStatus.IN_PROGRESS


def percent_for_status(status: TaskStatus, current: int) -> int:
    """Where the slider goes when the status is set directly.

    To do is 0 and done is 100. In progress keeps the current value if it
    already means in progress, so re-saving an in-progress task never moves
    its slider; otherwise it starts at ``IN_PROGRESS_PERCENT``.
    """
    if status == TaskStatus.TODO:
        return 0
    if status == TaskStatus.DONE:
        return 100
    if 0 < current < 100:
        return current
    return IN_PROGRESS_PERCENT


class ConflictStatus(StrEnum):
    """Where a parked push (a file conflict waiting for a lead) is.

    ``open``: waiting. ``resolved``: a lead chose, and the result is on the
    server. ``replaced``: the same person pushed again before anyone chose,
    so that newer push is the one waiting now.
    """

    OPEN = "open"
    RESOLVED = "resolved"
    REPLACED = "replaced"
