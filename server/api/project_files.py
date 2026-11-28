"""Project file routes: what's on the server, pull, and push (2026-11-28).

The rules (who may, what is refused, how conflicts are parked) live in
``server.services.project_files_service``. Commits travel as git bundle
files: the pull answer *is* the bundle, and a push uploads one.

The push route is exempt from the general request-size limit
(``server.api.protection.UNLIMITED_PATHS``) and enforces the server's own
upload limit instead (server settings, 200 MB by default) while saving the
upload to a scratch file.
"""

import logging
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session as OrmSession
from starlette.background import BackgroundTask

from server.api.deps import get_current_user
from server.api.errors import KNOWN_ERRORS, http_error
from server.db.session import get_db
from server.models.user import User
from server.schemas.project_files import FilesInfoOut, PushOut
from server.services import git_store, project_files_service, server_settings_service

logger = logging.getLogger(__name__)

router = APIRouter(tags=["project files"])

#: How much of an upload is read at a time.
CHUNK_SIZE = 1024 * 1024


def _git_failed(exc: git_store.GitError) -> HTTPException:
    """An unexpected git failure: the details (paths on the host) go to the log only."""
    logger.error("Project files: %s", exc)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Something went wrong with the project's files on the server",
    )


@router.get("/projects/{project_id}/files", response_model=FilesInfoOut)
def files_info(
    project_id: int,
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> FilesInfoOut:
    """Whether project files work here, the newest version, and each task's folder."""
    try:
        found = project_files_service.info(db, project_id, current_user)
    except KNOWN_ERRORS as exc:
        raise http_error(exc) from None
    except git_store.GitError as exc:
        raise _git_failed(exc) from None
    return FilesInfoOut(
        files_id=found.files_id,
        git_available=found.git_available,
        head=found.head,
        task_folders=found.task_folders,
    )


@router.get("/projects/{project_id}/files/bundle")
def download_bundle(
    project_id: int,
    # Anchored: FastAPI's ``pattern`` only has to match somewhere in the value.
    have: str | None = Query(default=None, pattern=f"^{git_store.OID.pattern}$"),
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> Response:
    """Pull: the versions the caller doesn't have yet (after ``have``), as a git
    bundle file. 204 when they're already up to date."""
    try:
        bundle = project_files_service.bundle_for(db, project_id, current_user, have)
    except KNOWN_ERRORS as exc:
        raise http_error(exc) from None
    except git_store.GitError as exc:
        raise _git_failed(exc) from None
    if bundle is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return FileResponse(
        bundle,
        media_type="application/octet-stream",
        filename="project.bundle",
        background=BackgroundTask(shutil.rmtree, bundle.parent, ignore_errors=True),
    )


def _save_upload(upload: UploadFile, dest: Path, limit: int) -> None:
    """Copy the upload to ``dest``, refusing (413) once it passes ``limit`` bytes."""
    size = 0
    with open(dest, "wb") as out:
        while chunk := upload.file.read(CHUNK_SIZE):
            size += len(chunk)
            if size > limit:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"This push is larger than the server's limit of "
                    f"{limit // (1024 * 1024)} MB. Push fewer changes at a time, or ask "
                    "the person hosting to raise the limit.",
                )
            out.write(chunk)


@router.post("/projects/{project_id}/files/push", response_model=PushOut)
def push(
    project_id: int,
    bundle: UploadFile = File(...),  # noqa: B008
    db: OrmSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> PushOut:
    """Push: the caller's new versions, as a git bundle file."""
    limit = server_settings_service.get_settings(db).max_upload_size_bytes
    scratch = Path(tempfile.mkdtemp(prefix="kairos-push-"))
    try:
        path = scratch / "push.bundle"
        try:
            _save_upload(bundle, path, limit)
        finally:
            bundle.file.close()
        try:
            result = project_files_service.push(db, project_id, current_user, path)
        except KNOWN_ERRORS as exc:
            raise http_error(exc) from None
        except git_store.GitError as exc:
            raise _git_failed(exc) from None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return PushOut(
        outcome=result.outcome,
        head=result.head,
        conflict_id=result.conflict_id,
        conflict_paths=list(result.conflict_paths),
    )
