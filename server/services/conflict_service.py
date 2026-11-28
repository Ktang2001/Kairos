"""File conflicts: a lead decides which version of each file to keep (2026-11-28).

A push that changed a file someone else also changed is parked
(``project_files_service.push``): nothing is overwritten, and a
``FileConflict`` waits here. The project's team lead, its own project lead,
or an admin opens it on the Conflicts page, compares the two versions of
each file -- side by side as documents, or as page pictures -- and chooses
for each one:

* ``current``: keep the version on the server, drop the pushed one;
* ``incoming``: keep the pushed version, drop the one on the server;
* ``both``: keep the server's version, and save the pushed one next to it
  as "<name> (<who>'s version).<ext>".

Everything else in the push (files nobody else touched) is kept as it is.
The result is one new commit on the server combining the two, so the full
history -- including both versions of every file -- stays, and everyone gets
the outcome on their next pull.

The person who pushed can see their own parked push (and compare it) but not
decide it. Everyone else gets ``ConflictNotFound``.

What's in conflict is always worked out again from the repository rather
than trusted from when the push arrived: if someone pushed in the meantime,
the files a lead is looking at may have changed, and a decision made on an
out-of-date view is refused (``ConflictChanged``) instead of applied.
"""

import json
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import selectinload

from server.models.file_conflict import FileConflict
from server.models.project import Project
from server.models.team import Team
from server.models.user import User
from server.services import (
    document_compare,
    document_pages,
    git_store,
    project_files_service,
    project_service,
    task_service,
)
from server.services.document_compare.limits import MAX_FILE_BYTES
from server.services.git_store import Entry
from shared.statuses import ConflictStatus, ProjectStatus

KEEP_CURRENT, KEEP_INCOMING, KEEP_BOTH = "current", "incoming", "both"

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


class ConflictNotFound(Exception):
    """No such conflict, or the caller may not see it."""


class ConflictClosed(Exception):
    """The conflict has already been decided (or replaced by a newer push)."""


class ConflictChanged(Exception):
    """The files in conflict changed since the caller looked (someone pushed)."""


class ChoiceMissing(Exception):
    """A decision is needed for every file in conflict."""


class FileNotInConflict(Exception):
    """That file isn't one of this conflict's files."""


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# -------------------------------------------------------------- who may see it


@dataclass(frozen=True)
class _Found:
    conflict: FileConflict
    project: Project
    team: Team
    can_resolve: bool


def _find(db: OrmSession, conflict_id: int, user: User) -> _Found:
    conflict = db.scalar(
        select(FileConflict)
        .where(FileConflict.id == conflict_id)
        .options(selectinload(FileConflict.submitted_by).selectinload(User.role))
    )
    if conflict is None:
        raise ConflictNotFound(conflict_id)
    try:
        project, team = project_service.get_visible_project(db, conflict.project_id, user)
    except project_service.ProjectNotFound:
        raise ConflictNotFound(conflict_id) from None
    can_resolve = project_service.can_lead_project(project, team, user)
    if not can_resolve and conflict.submitted_by_id != user.id:
        raise ConflictNotFound(conflict_id)
    return _Found(conflict, project, team, can_resolve)


@dataclass(frozen=True)
class Listed:
    """A waiting conflict as the Conflicts page lists it."""

    conflict: FileConflict
    project: Project
    team: Team
    can_resolve: bool

    @property
    def file_paths(self) -> list[str]:
        try:
            return list(json.loads(self.conflict.file_paths))
        except ValueError:
            return []


def list_for(db: OrmSession, user: User) -> list[Listed]:
    """Every waiting conflict ``user`` may decide, and the ones they pushed,
    oldest first."""
    waiting = db.scalars(
        select(FileConflict)
        .where(FileConflict.status == ConflictStatus.OPEN)
        .options(selectinload(FileConflict.submitted_by).selectinload(User.role))
        .order_by(FileConflict.created_at, FileConflict.id)
    )
    found = []
    for conflict in waiting:
        try:
            project, team = project_service.get_visible_project(db, conflict.project_id, user)
        except project_service.ProjectNotFound:
            continue
        can_resolve = project_service.can_lead_project(project, team, user)
        if can_resolve or conflict.submitted_by_id == user.id:
            found.append(Listed(conflict, project, team, can_resolve))
    return found


# ----------------------------------------------------------- what's in conflict


@dataclass(frozen=True)
class Side:
    """One version of a conflicted file."""

    oid: str
    size: int
    changed_by: str | None
    changed_at: datetime | None


@dataclass(frozen=True)
class ConflictFile:
    """A file both sides changed, and its two versions (None: deleted on that side)."""

    path: str
    kind: str
    current: Side | None
    incoming: Side | None


@dataclass(frozen=True)
class Detail:
    found: _Found
    head: str
    files: list[ConflictFile]


def _kind(conflicted: git_store.ConflictedFile) -> str:
    """How a file came to be in conflict, for the page to explain."""
    if conflicted.base is None:
        return "both_added"
    if conflicted.current is None:
        return "deleted_current"
    if conflicted.incoming is None:
        return "deleted_incoming"
    return "both_changed"


def _side(repo: Path, entry: Entry | None, rev: str, path: str) -> Side | None:
    if entry is None:
        return None
    change = git_store.last_change(repo, rev, path)
    return Side(
        oid=entry.oid,
        size=git_store.blob_size(repo, entry.oid),
        changed_by=change[0] if change else None,
        changed_at=datetime.fromtimestamp(change[1], UTC).replace(tzinfo=None) if change else None,
    )


def _merge_now(repo: Path, conflict: FileConflict) -> tuple[str, git_store.MergeResult]:
    """Combine the parked push with the server's ``main`` as it is now."""
    tip = git_store.head(repo)
    if tip is None:  # pragma: no cover - a conflict needs a repository with history
        raise ConflictNotFound(conflict.id)
    return tip, git_store.merge(repo, tip, conflict.incoming_commit)


def detail(db: OrmSession, conflict_id: int, user: User) -> Detail:
    """The conflict, with what's in conflict *now* and both versions of each file."""
    found = _find(db, conflict_id, user)
    git_store.require_git()
    repo = project_files_service.repo_path(db, found.project)
    tip, result = _merge_now(repo, found.conflict)
    files = [
        ConflictFile(
            path=c.path,
            kind=_kind(c),
            current=_side(repo, c.current, tip, c.path),
            incoming=_side(repo, c.incoming, found.conflict.incoming_commit, c.path),
        )
        for c in result.conflicts
    ]
    return Detail(found=found, head=tip, files=files)


def _entry(
    db: OrmSession, conflict_id: int, user: User, path: str, side: str
) -> tuple[Path, Entry | None, _Found]:
    """One version of one of the conflict's files (None if that side deleted it)."""
    found = _find(db, conflict_id, user)
    git_store.require_git()
    repo = project_files_service.repo_path(db, found.project)
    _tip, result = _merge_now(repo, found.conflict)
    for conflicted in result.conflicts:
        if conflicted.path == path:
            return repo, conflicted.current if side == KEEP_CURRENT else conflicted.incoming, found
    raise FileNotInConflict(path)


def save_version(db: OrmSession, conflict_id: int, user: User, path: str, side: str) -> Path:
    """One version of a conflicted file, written to a scratch folder (for
    "Open"). The caller deletes the file's folder."""
    repo, entry, _found = _entry(db, conflict_id, user, path, side)
    if entry is None:
        raise FileNotInConflict(path)
    folder = Path(tempfile.mkdtemp(prefix="kairos-version-"))
    dest = folder / "version"
    git_store.save_blob(repo, entry.oid, dest)
    return dest


def _read(repo: Path, entry: Entry | None) -> bytes | None:
    """A version's bytes for comparing; too-big files aren't read at all."""
    if entry is None:
        return None
    if git_store.blob_size(repo, entry.oid) > MAX_FILE_BYTES:
        return b"\0" * (MAX_FILE_BYTES + 1)  # compare() refuses it as too big, unread
    return git_store.read_blob(repo, entry.oid)


def compare(db: OrmSession, conflict_id: int, user: User, path: str) -> dict:
    """The two versions of ``path`` compared as documents (``document_compare``)."""
    repo, current, _found = _entry(db, conflict_id, user, path, KEEP_CURRENT)
    _repo, incoming, _found = _entry(db, conflict_id, user, path, KEEP_INCOMING)
    return document_compare.compare(path, _read(repo, current), _read(repo, incoming))


def pages(db: OrmSession, conflict_id: int, user: User, path: str, side: str) -> Path:
    """One version of ``path`` as a PDF of its pages (``document_pages``)."""
    repo, entry, _found = _entry(db, conflict_id, user, path, side)
    if entry is None:
        raise FileNotInConflict(path)
    cache = project_files_service.repos_root(db) / ".previews" / f"{entry.oid}.pdf"
    if git_store.blob_size(repo, entry.oid) > 4 * MAX_FILE_BYTES:
        raise document_pages.ConversionFailed("too big")
    return document_pages.to_pdf(git_store.read_blob(repo, entry.oid), path, cache)


# ------------------------------------------------------------------- deciding


def _label(name: str) -> str:
    """A person's name made safe for a file name ("Lena's version")."""
    clean = " ".join(_ILLEGAL.sub(" ", name).split()).strip(". ")[:40]
    return f"{clean}'s version" if clean else "incoming version"


def both_name(path: str, who: str, taken: set[str]) -> str:
    """Where "keep both" saves the pushed version: next to the original, as
    "<name> (<who>'s version).<ext>", numbered if that is taken too."""
    original = PurePosixPath(path)
    stem, suffix = original.stem, original.suffix
    if not stem:  # a name like ".notes": no extension to keep apart
        stem, suffix = original.name, ""
    label = _label(who)
    n = 1
    while True:
        name = f"{stem} ({label}){suffix}" if n == 1 else f"{stem} ({label} {n}){suffix}"
        candidate = str(original.with_name(name)) if original.parent != PurePosixPath(".") else name
        if candidate.casefold() not in taken:
            return candidate
        n += 1


@dataclass(frozen=True)
class Choice:
    """A lead's decision for one file, and the two versions they were looking at."""

    keep: str
    current_oid: str | None
    incoming_oid: str | None


@dataclass(frozen=True)
class Resolved:
    head: str
    saved_as: dict[str, str]


def resolve(db: OrmSession, conflict_id: int, actor: User, choices: dict[str, Choice]) -> Resolved:
    """Apply a lead's decisions and put the combined result on the server."""
    found = _find(db, conflict_id, actor)
    if not found.can_resolve:
        raise project_service.NotProjectLead(found.project.id)
    if found.project.status == ProjectStatus.COMPLETED:
        raise task_service.ProjectCompleted(found.project.id)
    if found.conflict.status != ConflictStatus.OPEN:
        raise ConflictClosed(conflict_id)
    git_store.require_git()
    repo = project_files_service.repo_path(db, found.project)
    incoming = found.conflict.incoming_commit
    submitter = found.conflict.submitted_by.name
    actor_id, actor_name, actor_email = actor.id, actor.name, actor.email
    db.commit()  # let go of the database's write lock during the git work

    with project_files_service.locked(repo):
        tip, result = _merge_now(repo, found.conflict)
        _check_still_the_same(result, choices)
        files = git_store.list_files(repo, result.tree)
        taken = {path.casefold() for path in files}
        changes: dict[str, Entry | None] = {}
        saved_as: dict[str, str] = {}
        lines = []
        for conflicted in result.conflicts:
            keep = choices[conflicted.path].keep
            if keep == KEEP_INCOMING:
                changes[conflicted.path] = conflicted.incoming
                lines.append(f"- {conflicted.path}: kept {submitter}'s version")
            elif keep == KEEP_BOTH and conflicted.current and conflicted.incoming:
                changes[conflicted.path] = conflicted.current
                other = both_name(conflicted.path, submitter, taken)
                taken.add(other.casefold())
                changes[other] = conflicted.incoming
                saved_as[conflicted.path] = other
                lines.append(f"- {conflicted.path}: kept both ({submitter}'s is {other})")
            elif keep == KEEP_BOTH:
                # Only one side still has the file: keeping both keeps that one.
                changes[conflicted.path] = conflicted.current or conflicted.incoming
                lines.append(f"- {conflicted.path}: kept the version that still exists")
            else:
                changes[conflicted.path] = conflicted.current
                lines.append(f"- {conflicted.path}: kept the current version")
        message = f"Resolved the conflicting changes {submitter} pushed\n\n" + "\n".join(lines)
        commit = git_store.write_commit(
            repo,
            [tip, incoming],
            changes,
            message,
            author_name=actor_name,
            author_email=actor_email,
            start_tree=result.tree,
        )
        git_store.update_main(repo, commit, tip, f"kairos: resolved by {actor_name}")

    conflict = db.get(FileConflict, conflict_id)
    conflict.status = ConflictStatus.RESOLVED
    conflict.resolved_by_id = actor_id
    conflict.resolved_at = utcnow()
    conflict.result_commit = commit
    db.commit()
    return Resolved(head=commit, saved_as=saved_as)


def _check_still_the_same(result: git_store.MergeResult, choices: dict[str, Choice]) -> None:
    """Refuse decisions made on an out-of-date view of the conflict."""
    now = {c.path: c for c in result.conflicts}
    missing = set(now) - set(choices)
    if set(choices) - set(now):
        raise ConflictChanged
    for path, choice in choices.items():
        conflicted = now[path]
        current = conflicted.current.oid if conflicted.current else None
        incoming = conflicted.incoming.oid if conflicted.incoming else None
        if (choice.current_oid, choice.incoming_oid) != (current, incoming):
            raise ConflictChanged
    if missing:
        raise ChoiceMissing
