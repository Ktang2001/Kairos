"""Conflict routes: parked pushes, comparing versions, and deciding (2026-11-28).

The rules -- who may see and decide, and how a decision is applied -- live
in ``server.services.conflict_service``. A file is always named by its path
inside the project, and must be one of the conflict's files (404 otherwise),
so these routes can only ever hand out the two versions in question.
"""

import logging
import shutil
from pathlib import PurePosixPath
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session as OrmSession
from starlette.background import BackgroundTask

from server.api.deps import get_current_user
from server.api.errors import KNOWN_ERRORS, http_error
from server.db.session import get_db
from server.models.user import User
from server.schemas.conflict import (
    ConflictDetailOut,
    ConflictFileOut,
    ConflictOut,
    ConflictSideOut,
    ResolveIn,
    ResolveOut,
)
from server.schemas.user import to_user_out
from server.services import conflict_service, document_compare, git_store

logger = logging.getLogger(__name__)

router = APIRouter(tags=["conflicts"])

Side = Literal["current", "incoming"]
#: A file's path inside the project, as git names it.
FilePath = Query(min_length=1, max_length=4096)


def _git_failed(exc: git_store.GitError) -> HTTPException:
    """An unexpected git failure: the details (paths on the host) go to the log only."""
    logger.error("Conflicts: %s", exc)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Something went wrong with the project's files on the server",
    )


def _summary(conflict, project, team, can_resolve: bool, paths: list[str]) -> dict:
    return {
        "id": conflict.id,
        "project_id": project.id,
        "project_name": project.name,
        "team_id": team.id,
        "team_name": team.name,
        "submitted_by": to_user_out(conflict.submitted_by),
        "created_at": conflict.created_at,
        "status": conflict.status,
        "file_paths": paths,
        "can_resolve": can_resolve,
    }


def _side(side: conflict_service.Side | None) -> ConflictSideOut | None:
    if side is None:
        return None
    return ConflictSideOut(
        oid=side.oid, size=side.size, changed_by=side.changed_by, changed_at=side.changed_at
    )


@router.get("/conflicts", response_model=list[ConflictOut])
def list_conflicts(
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> list[ConflictOut]:
    """Waiting conflicts the caller may decide, and their own waiting pushes."""
    return [
        ConflictOut(**_summary(x.conflict, x.project, x.team, x.can_resolve, x.file_paths))
        for x in conflict_service.list_for(db, current_user)
    ]


@router.get("/conflicts/{conflict_id}", response_model=ConflictDetailOut)
def get_conflict(
    conflict_id: int,
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> ConflictDetailOut:
    """The conflict and both versions of each file in it, as they stand now."""
    try:
        found = conflict_service.detail(db, conflict_id, current_user)
    except KNOWN_ERRORS as exc:
        raise http_error(exc) from None
    except git_store.GitError as exc:
        raise _git_failed(exc) from None
    f = found.found
    files = [
        ConflictFileOut(
            path=file.path,
            kind=file.kind,
            compare_kind=document_compare.kind_of(file.path),
            current=_side(file.current),
            incoming=_side(file.incoming),
        )
        for file in found.files
    ]
    paths = [file.path for file in found.files]
    return ConflictDetailOut(
        **_summary(f.conflict, f.project, f.team, f.can_resolve, paths),
        head=found.head,
        files=files,
    )


@router.get("/conflicts/{conflict_id}/compare")
def compare_file(
    conflict_id: int,
    path: str = FilePath,
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> dict:
    """The two versions of one file compared as documents: wording and formatting."""
    try:
        return conflict_service.compare(db, conflict_id, current_user, path)
    except KNOWN_ERRORS as exc:
        raise http_error(exc) from None
    except git_store.GitError as exc:
        raise _git_failed(exc) from None


@router.get("/conflicts/{conflict_id}/file")
def download_version(
    conflict_id: int,
    side: Side,
    path: str = FilePath,
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> FileResponse:
    """One version of one file, to open in Word, Excel, LibreOffice..."""
    try:
        saved = conflict_service.save_version(db, conflict_id, current_user, path, side)
    except KNOWN_ERRORS as exc:
        raise http_error(exc) from None
    except git_store.GitError as exc:
        raise _git_failed(exc) from None
    return FileResponse(
        saved,
        media_type="application/octet-stream",
        filename=PurePosixPath(path).name,
        background=BackgroundTask(shutil.rmtree, saved.parent, ignore_errors=True),
    )


@router.get("/conflicts/{conflict_id}/pages")
def page_pictures(
    conflict_id: int,
    side: Side,
    path: str = FilePath,
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> FileResponse:
    """One version of one file as a PDF of its pages (needs LibreOffice on the host)."""
    try:
        pdf = conflict_service.pages(db, conflict_id, current_user, path, side)
    except KNOWN_ERRORS as exc:
        raise http_error(exc) from None
    except git_store.GitError as exc:
        raise _git_failed(exc) from None
    return FileResponse(pdf, media_type="application/pdf")


@router.post("/conflicts/{conflict_id}/resolve", response_model=ResolveOut)
def resolve(
    conflict_id: int,
    payload: ResolveIn,
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> ResolveOut:
    """Apply a decision for every file: the team's lead, the project's lead or an admin."""
    choices = {
        choice.path: conflict_service.Choice(choice.keep, choice.current_oid, choice.incoming_oid)
        for choice in payload.choices
    }
    try:
        result = conflict_service.resolve(db, conflict_id, current_user, choices)
    except KNOWN_ERRORS as exc:
        raise http_error(exc) from None
    except git_store.GitError as exc:
        raise _git_failed(exc) from None
    return ResolveOut(head=result.head, saved_as=result.saved_as)
