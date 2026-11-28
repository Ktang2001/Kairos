"""Response shapes for the project file routes (server/api/project_files.py)."""

from typing import Literal

from pydantic import BaseModel


class FilesInfoOut(BaseModel):
    """GET /projects/{id}/files.

    ``git_available`` is False when the hosting computer has no (new enough)
    git; the client then explains instead of offering push and pull.
    ``head`` is the newest version on the server. ``task_folders`` maps each
    task id (as text) to its folder's name. ``files_id`` names this project's
    files, so a copy on someone's computer can check it belongs to this project.
    """

    files_id: str
    git_available: bool
    head: str | None
    task_folders: dict[str, str]


class PushOut(BaseModel):
    """POST /projects/{id}/files/push: how the push ended.

    ``fast_forward``/``merged``: it's on the server (after ``merged``, pull to
    get everyone else's changes too). ``up_to_date``: nothing new was sent.
    ``conflict``: someone else changed ``conflict_paths`` too, so the push is
    waiting (``conflict_id``) for the team's lead, the project's lead or an
    admin to choose which versions to keep.
    """

    outcome: Literal["up_to_date", "fast_forward", "merged", "conflict"]
    head: str
    conflict_id: int | None = None
    conflict_paths: list[str] = []
