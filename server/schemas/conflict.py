"""Request and response shapes for the conflict routes (server/api/conflicts.py)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from server.schemas.user import UserOut


class ConflictOut(BaseModel):
    """A parked push, as the Conflicts page lists it.

    ``can_resolve``: the caller may decide it (the team's lead, the project's
    lead or an admin); otherwise it's their own push, waiting.
    """

    id: int
    project_id: int
    project_name: str
    team_id: int
    team_name: str
    submitted_by: UserOut
    created_at: datetime
    status: str
    file_paths: list[str]
    can_resolve: bool


class ConflictSideOut(BaseModel):
    """One version of a conflicted file: its git id, size, and who last changed it."""

    oid: str
    size: int
    changed_by: str | None
    changed_at: datetime | None


class ConflictFileOut(BaseModel):
    """A file in conflict, with both versions (null: deleted on that side).

    ``kind``: ``both_changed``, ``both_added``, ``deleted_current`` (deleted
    on the server, changed in the push) or ``deleted_incoming`` (the
    reverse). ``compare_kind``: how the page can show it -- ``document``,
    ``spreadsheet``, ``presentation``, ``image`` or ``other``.
    """

    path: str
    kind: str
    compare_kind: str
    current: ConflictSideOut | None
    incoming: ConflictSideOut | None


class ConflictDetailOut(ConflictOut):
    """GET /conflicts/{id}: the files in conflict as they stand now."""

    head: str
    files: list[ConflictFileOut]


class ChoiceIn(BaseModel):
    """A decision for one file, with the two versions the lead was looking at
    (so a decision made on an out-of-date view is refused)."""

    path: str = Field(min_length=1, max_length=4096)
    keep: Literal["current", "incoming", "both"]
    current_oid: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    incoming_oid: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class ResolveIn(BaseModel):
    """Body of POST /conflicts/{id}/resolve: one decision per file in conflict."""

    choices: list[ChoiceIn] = Field(max_length=10_000)


class ResolveOut(BaseModel):
    """The new version on the server, and where "keep both" saved each pushed file."""

    head: str
    saved_as: dict[str, str]
