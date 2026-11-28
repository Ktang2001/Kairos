"""Project files: each project's documents, with their full history (2026-11-28).

Every project has one git repository on the hosting computer, at
``<upload folder>/project-files/<Project.files_id>.git`` (``repo_path``), and
every person keeps a copy of it -- a real git repository too -- in a folder
they choose on their own computer (client/files/local_repo.py). Each task has
a folder inside it, named after the task.

* **Pull** (``bundle_for``): the commits the person is missing, as one file.
* **Push** (``push``): their new commits, as one file. If nobody else changed
  anything meanwhile, ``main`` simply moves on to them. If others changed
  *other* files, the two are combined automatically. If someone else changed
  one of the *same* files, nothing is overwritten: the push is parked as a
  ``FileConflict`` for the team's lead, the project's lead or an admin to
  decide (``conflict_service``).
* Old versions are never thrown away: going back to an earlier version is a
  new commit that brings the old files back (done on the client).

Who: the team's members and admins may pull and push, the same people who may
edit tasks. Everyone else gets ``ProjectNotFound``. A completed project can be
pulled but not pushed to (``task_service.ProjectCompleted``), like its tasks.

Task folders are kept in step with the tasks by ``sync_task_folders``, which
runs before every pull and push: a new task gets a folder (holding an empty
``.keep`` file, since git can't store an empty folder), a renamed task's
folder is renamed with everything in it, and a deleted task's folder is left
where it is so nothing is lost. Which folder belongs to which task is recorded
*inside* the repository, in ``.kairos/folders.json``, so a client can find a
task's folder even offline. People can't change ``.kairos/`` themselves: a
push that does is refused.

Not encrypted at rest, unlike chat attachments (an accepted limitation, see
context.md section 8): the repositories are ordinary git repositories, so
any git tool can open and recover them.
"""

import json
import re
import tempfile
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from sqlalchemy.orm import Session as OrmSession

from server.models.file_conflict import FileConflict
from server.models.project import Project
from server.models.user import User
from server.services import git_store, project_service, server_settings_service, task_service
from server.services.git_store import Entry
from shared.statuses import ConflictStatus, ProjectStatus

#: The folder, inside the server's upload folder, that holds the repositories.
REPOS_FOLDER = "project-files"
#: Kairos's own bookkeeping inside each repository. Clients can't change it.
KAIROS_DIR = ".kairos"
FOLDERS_FILE = f"{KAIROS_DIR}/folders.json"
#: Holds a task folder open while it has no documents yet.
KEEP_FILE = ".keep"
#: Who the server's own commits (new and renamed task folders) are by.
SERVER_NAME = "Kairos"
SERVER_EMAIL = "kairos@localhost"
#: A task folder name's limit: well inside Windows' path-length limits.
MAX_FOLDER_NAME_LENGTH = 80
FILE_MODE = "100644"

#: What git ignores in every project: the temporary files Office and
#: LibreOffice keep next to an open document, and files the operating system
#: adds to folders on its own. Committed in the first commit, so every copy
#: has it.
GITIGNORE = """\
# Kairos keeps these out of the project's history: temporary files that
# Microsoft Office and LibreOffice create while a document is open, and
# files the operating system adds to folders by itself.
~$*
.~lock.*#
*.tmp
~*.tmp
Thumbs.db
desktop.ini
.DS_Store
"""

#: Characters Windows refuses in a file name, and control characters.
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
#: Names Windows reserves for devices, with or without an extension.
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{n}" for n in range(1, 10)}
    | {f"LPT{n}" for n in range(1, 10)}
)
_FILES_ID = re.compile(r"[0-9a-f]{32}")


# ---------------------------------------------------------------- refusals


class PushRejected(Exception):
    """A push was refused and nothing changed. Subclasses say why."""


class PushNotABundle(PushRejected):
    """What arrived isn't a bundle of this project's files."""


class PushHasLinks(PushRejected):
    """The push adds a shortcut/link or a repository inside the repository."""


class PushChangesKairosFolder(PushRejected):
    """The push changes Kairos's own ``.kairos`` folder."""


class PushWrongAuthor(PushRejected):
    """A new version is signed with someone else's email address."""


# ------------------------------------------------------------- where it lives


def repos_root(db: OrmSession) -> Path:
    """The folder holding every project's repository (made if missing)."""
    settings = server_settings_service.get_settings(db)
    root = Path(settings.upload_root).expanduser().resolve() / REPOS_FOLDER
    root.mkdir(parents=True, exist_ok=True)
    return root


def repo_path(db: OrmSession, project: Project) -> Path:
    """Where ``project``'s repository is on the hosting computer."""
    if not _FILES_ID.fullmatch(project.files_id or ""):  # pragma: no cover - set by the model
        raise ValueError("project has no valid files_id")
    return repos_root(db) / f"{project.files_id}.git"


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


@contextmanager
def _locked(repo: Path) -> Iterator[None]:
    """One change at a time to each repository (pushes, folder updates,
    resolutions), so two can never interleave. ``update_main`` also refuses
    to move ``main`` if it moved underneath, as a second line of defence."""
    with _locks_guard:
        lock = _locks.setdefault(str(repo), threading.Lock())
    with lock:
        yield


def _blob(repo: Path, data: bytes) -> Entry:
    return Entry(FILE_MODE, git_store.hash_blob(repo, data))


def ensure_repo(repo: Path) -> str:
    """Make the repository with its first commit if it doesn't exist yet, and
    return the commit ``main`` is at. Call with the repository's lock held."""
    if not (repo / "HEAD").exists():
        git_store.init_repo(repo)
    tip = git_store.head(repo)
    if tip is not None:
        return tip
    first = git_store.write_commit(
        repo,
        [],
        {
            ".gitignore": _blob(repo, GITIGNORE.encode()),
            FOLDERS_FILE: _blob(repo, _folders_json({})),
        },
        "Started this project's files",
        author_name=SERVER_NAME,
        author_email=SERVER_EMAIL,
    )
    git_store.update_main(repo, first, None, "kairos: start")
    return first


# ----------------------------------------------------------- task folders


def sanitize_folder_name(title: str, task_id: int) -> str:
    """A folder name for a task that works on Windows, macOS and Linux.

    Characters Windows refuses become spaces, runs of spaces become one,
    leading dots (hidden folders) and trailing dots and spaces (which Windows
    drops) go, reserved device names get an underscore, and the result is cut
    to ``MAX_FOLDER_NAME_LENGTH``. A title with nothing usable left becomes
    "Task <id>".
    """
    name = " ".join(_ILLEGAL.sub(" ", title).split())
    name = name[:MAX_FOLDER_NAME_LENGTH].lstrip(". ").rstrip(". ")
    if not name:
        return f"Task {task_id}"
    if name.split(".")[0].strip().upper() in _RESERVED:
        name = f"_{name}"
    return name


def _folders_json(folders: dict[str, str]) -> bytes:
    """``.kairos/folders.json``: which folder belongs to which task id."""
    body = {"version": 1, "tasks": dict(sorted(folders.items(), key=lambda kv: int(kv[0])))}
    return (json.dumps(body, indent=2, ensure_ascii=False) + "\n").encode()


def _read_folders(repo: Path, files: dict[str, Entry]) -> dict[str, str]:
    """The task-id -> folder record in ``files`` (empty if missing or unreadable)."""
    entry = files.get(FOLDERS_FILE)
    if entry is None:
        return {}
    try:
        tasks = json.loads(git_store.read_blob(repo, entry.oid)).get("tasks", {})
    except (ValueError, AttributeError):
        return {}
    return {str(k): str(v) for k, v in tasks.items() if isinstance(v, str)}


@dataclass
class FolderPlan:
    """The changes that bring the task folders in line with the tasks."""

    folders: dict[str, str]
    changes: dict[str, Entry | None] = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)


def plan_task_folders(
    tasks: Iterable[tuple[int, str]],
    folders: dict[str, str],
    files: Mapping[str, Entry],
    keep_entry: Entry,
) -> FolderPlan:
    """Work out the folder changes for ``tasks`` (id, title), given the current
    task -> folder record and every file in the repository. Pure: no git.

    * A task with no folder yet gets one, named after it, holding ``.keep``.
      If a folder of that name already exists (made by hand), it is adopted.
    * A renamed task's folder is renamed, with everything in it.
    * A task whose folder has been emptied gets its ``.keep`` back.
    * A deleted task's folder stays, and keeps its name reserved.
    * Two tasks never share a folder; the later one gets " (2)", " (3)"...
      Names are compared ignoring case, as Windows and macOS do.
    """
    tasks = list(tasks)
    by_folder: dict[str, list[str]] = {}
    for path in files:
        top, sep, _rest = path.partition("/")
        if sep:
            by_folder.setdefault(top, []).append(path)
    existing = {name.casefold() for name in by_folder}
    #: Every recorded folder, deleted tasks' included, belongs to its task.
    owners = {name.casefold(): key for key, name in folders.items()}
    assigned: set[str] = set()

    def blocked(candidate: str, key: str, current: str | None) -> bool:
        """True if ``candidate`` can't be task ``key``'s folder."""
        folded = candidate.casefold()
        if folded in assigned or owners.get(folded, key) != key:
            return True
        # A rename never pours one folder into another that already exists.
        return current is not None and folded in existing and folded != current.casefold()

    plan = FolderPlan(folders=dict(folders))
    for task_id, title in sorted(tasks):
        key = str(task_id)
        base = sanitize_folder_name(title, task_id)
        current = folders.get(key)
        fits = current is not None and re.fullmatch(re.escape(base) + r"( \(\d+\))?", current)
        if fits and not blocked(current, key, current):
            name = current
        else:
            name, n = base, 2
            while blocked(name, key, current):
                name, n = f"{base} ({n})", n + 1
        assigned.add(name.casefold())
        plan.folders[key] = name

        if current is not None and current != name and current in by_folder:
            for path in by_folder[current]:
                plan.changes[path] = None
                plan.changes[name + path[len(current) :]] = files[path]
            plan.messages.append(f'Renamed folder "{current}" to "{name}" (task renamed)')
        elif name not in by_folder:
            plan.changes[f"{name}/{KEEP_FILE}"] = keep_entry
            plan.messages.append(
                f'Added folder "{name}" for a task'
                if current is None
                else f'Put back the folder "{name}" for its task'
            )
    return plan


def _sync_locked(repo: Path, tasks: list[tuple[int, str]]) -> str:
    """``sync_task_folders`` with the repository's lock already held."""
    tip = ensure_repo(repo)
    files = git_store.list_files(repo, tip)
    folders = _read_folders(repo, files)
    plan = plan_task_folders(tasks, folders, files, _blob(repo, b""))
    if not plan.changes and plan.folders == folders:
        return tip
    plan.changes[FOLDERS_FILE] = _blob(repo, _folders_json(plan.folders))
    commit = git_store.write_commit(
        repo,
        [tip],
        plan.changes,
        "\n".join(plan.messages) or "Updated task folders",
        author_name=SERVER_NAME,
        author_email=SERVER_EMAIL,
    )
    git_store.update_main(repo, commit, tip, "kairos: task folders")
    return commit


def sync_task_folders(repo: Path, tasks: list[tuple[int, str]]) -> str:
    """Bring the task folders in line with ``tasks`` (commits only if something
    changed) and return the commit ``main`` is at."""
    with _locked(repo):
        return _sync_locked(repo, tasks)


# ----------------------------------------------------------------- reading


@dataclass(frozen=True)
class FilesInfo:
    """What a client needs to know before pulling."""

    git_available: bool
    head: str | None
    task_folders: dict[str, str]


def _project_and_repo(
    db: OrmSession, project_id: int, actor: User
) -> tuple[Project, Path, list[tuple[int, str]]]:
    """The visible project, its repository and its tasks, or ``ProjectNotFound``."""
    project, _team = project_service.get_visible_project(db, project_id, actor)
    tasks = [(task.id, task.title) for task in project.tasks]
    return project, repo_path(db, project), tasks


def info(db: OrmSession, project_id: int, actor: User) -> FilesInfo:
    """Whether project files work on this server, where ``main`` is, and each
    task's folder. With no git installed, says so instead of failing."""
    _project, repo, tasks = _project_and_repo(db, project_id, actor)
    if git_store.find_git() is None:
        return FilesInfo(git_available=False, head=None, task_folders={})
    with _locked(repo):
        tip = _sync_locked(repo, tasks)
        folders = _read_folders(repo, git_store.list_files(repo, tip))
    return FilesInfo(git_available=True, head=tip, task_folders=folders)


def bundle_for(db: OrmSession, project_id: int, actor: User, have: str | None) -> Path | None:
    """A bundle file of the commits the caller is missing (after ``have``), or
    None if they are up to date. The caller deletes the file's folder."""
    _project, repo, tasks = _project_and_repo(db, project_id, actor)
    git_store.require_git()
    folder = Path(tempfile.mkdtemp(prefix="kairos-pull-"))
    bundle = folder / "project.bundle"
    try:
        with _locked(repo):
            _sync_locked(repo, tasks)
            made = git_store.bundle_since(repo, have, bundle)
    except BaseException:
        _remove(folder)
        raise
    if not made:
        _remove(folder)
        return None
    return bundle


def _remove(folder: Path) -> None:
    """Delete a scratch folder and what's in it."""
    for child in folder.iterdir():
        child.unlink(missing_ok=True)
    folder.rmdir()


# ------------------------------------------------------------------ pushing


@dataclass(frozen=True)
class PushResult:
    """How a push ended.

    ``outcome``: ``up_to_date`` (nothing new), ``fast_forward`` (the push
    simply became the latest), ``merged`` (combined with others' changes to
    other files; pull to see them) or ``conflict`` (parked for a lead:
    ``conflict_id``, ``conflict_paths``).
    """

    outcome: str
    head: str
    conflict_id: int | None = None
    conflict_paths: tuple[str, ...] = ()


def _kairos_entries(files: dict[str, Entry]) -> dict[str, Entry]:
    return {p: e for p, e in files.items() if p.startswith(f"{KAIROS_DIR}/")}


def _check_new_commits(repo: Path, incoming: str, tip: str, pusher_email: str) -> None:
    """Refuse links and sub-repositories, and versions signed by someone else."""
    if git_store.unusual_entries(repo, incoming, tip):
        raise PushHasLinks
    for commit in git_store.new_commits(repo, incoming, tip):
        if commit.author_email.casefold() != pusher_email.casefold():
            raise PushWrongAuthor


@dataclass(frozen=True)
class _Received:
    outcome: str
    head: str
    incoming: str | None = None
    main_at_submit: str | None = None
    paths: tuple[str, ...] = ()


def _receive(
    repo: Path, bundle: Path, tasks: list[tuple[int, str]], pusher_name: str, pusher_email: str
) -> _Received:
    """The git side of a push (no database). Takes the repository's lock."""
    with _locked(repo):
        tip = _sync_locked(repo, tasks)
        ref = f"refs/kairos/incoming/{uuid4().hex}"
        try:
            try:
                incoming = git_store.receive_bundle(repo, bundle, ref)
            except git_store.BadBundle:
                raise PushNotABundle from None
            if git_store.is_ancestor(repo, incoming, tip):
                return _Received("up_to_date", tip)
            _check_new_commits(repo, incoming, tip, pusher_email)

            if git_store.is_ancestor(repo, tip, incoming):
                if _kairos_entries(git_store.list_files(repo, incoming)) != _kairos_entries(
                    git_store.list_files(repo, tip)
                ):
                    raise PushChangesKairosFolder
                git_store.update_main(repo, incoming, tip, f"kairos: push by {pusher_name}")
                return _Received("fast_forward", incoming)

            try:
                result = git_store.merge(repo, tip, incoming)
            except git_store.GitError:
                raise PushNotABundle from None  # no shared history
            merged_kairos = _kairos_entries(git_store.list_files(repo, result.tree))
            kairos_conflict = any(c.path.startswith(f"{KAIROS_DIR}/") for c in result.conflicts)
            if kairos_conflict or merged_kairos != _kairos_entries(git_store.list_files(repo, tip)):
                raise PushChangesKairosFolder

            if result.clean:
                commit = git_store.write_commit(
                    repo,
                    [tip, incoming],
                    {},
                    f"Combined changes pushed by {pusher_name} with others' changes",
                    author_name=pusher_name,
                    author_email=pusher_email,
                    start_tree=result.tree,
                )
                git_store.update_main(repo, commit, tip, f"kairos: merge push by {pusher_name}")
                return _Received("merged", commit)

            # Park it: keep the commits for the lead, change nothing else.
            git_store.set_ref(repo, f"refs/kairos/conflicts/{incoming}", incoming)
            return _Received(
                "conflict",
                tip,
                incoming=incoming,
                main_at_submit=tip,
                paths=tuple(c.path for c in result.conflicts),
            )
        finally:
            git_store.delete_ref(repo, ref)


def push(db: OrmSession, project_id: int, actor: User, bundle: Path) -> PushResult:
    """Take in the caller's new commits (the bundle file at ``bundle``).

    The database's write lock is let go before the git work starts -- a big
    push can take a while, and nobody else's saves should wait for it -- and
    taken again only to record a conflict.
    """
    project, repo, tasks = _project_and_repo(db, project_id, actor)
    if project.status == ProjectStatus.COMPLETED:
        raise task_service.ProjectCompleted(project.id)
    git_store.require_git()
    actor_id, name, email = actor.id, actor.name, actor.email
    db.commit()  # ends the transaction: releases the write lock (server/db/session.py)

    received = _receive(repo, bundle, tasks, name, email)
    if received.outcome != "conflict":
        return PushResult(received.outcome, received.head)

    # This person's earlier parked pushes here are superseded by this one.
    for earlier in db.query(FileConflict).filter_by(
        project_id=project_id, submitted_by_id=actor_id, status=ConflictStatus.OPEN
    ):
        earlier.status = ConflictStatus.REPLACED
    conflict = FileConflict(
        project_id=project_id,
        submitted_by_id=actor_id,
        incoming_commit=received.incoming,
        main_at_submit=received.main_at_submit,
        file_paths=json.dumps(list(received.paths)),
        status=ConflictStatus.OPEN,
    )
    db.add(conflict)
    db.commit()
    return PushResult("conflict", received.head, conflict.id, received.paths)
