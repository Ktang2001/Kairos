"""The Files tab of a project, without any widgets (2026-11-28).

A project's files live in a folder on this computer (under a root folder the
person picks once per server) that is a full git repository
(client/files/local_repo.py), and on the server. This view model does the
work behind the tab's buttons:

* **Get project files**: make the project's folder and pull everything.
* **Save version**: save every change in the folder as a new version
  (works with the server off).
* **Pull**: bring in the server's newer versions. If you also have versions
  the server hasn't got, the two are combined; if you and someone else
  changed the *same* file, nothing changes here and you're told to push, so
  a lead can choose.
* **Push**: send your new versions. The server takes them as they are,
  combines them with others' changes to other files (then pulls the result
  in), or -- when someone else changed the same file -- keeps them waiting
  for the team's lead, the project's lead or an admin to choose.
* **Open / Restore** an earlier version (a restore is a new version; nothing
  is ever lost).

Settings (``QSettings``) are only read and written here, on the main thread;
each job gets a plain ``_Context`` of what it needs and returns a plain
``FilesState``, so nothing Qt is touched off the main thread.
"""

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Signal

from client.api_client import ApiClient, ApiError
from client.files import (
    Change,
    GitMissing,
    LocalProjectRepo,
    LocalRepoError,
    Version,
    find_git,
    project_folder_name,
)
from client.viewmodels.background import BackgroundRunner
from client.viewmodels.session import Session

GIT_MISSING = (
    "Kairos keeps project files with Git, which isn't installed on this computer. "
    "Install it from git-scm.com, then restart Kairos."
)


@dataclass(frozen=True)
class FilesState:
    """Everything the Files tab shows for one project."""

    project_id: int | None = None
    git_on_computer: bool = True
    #: None until the server has answered.
    git_on_server: bool | None = None
    root: Path | None = None
    #: This project's folder, once its files are on this computer.
    folder: Path | None = None
    files_id: str | None = None
    server_head: str | None = None
    changes: tuple[Change, ...] = ()
    history: tuple[Version, ...] = ()
    #: Versions saved here that the server hasn't got.
    ahead: int = 0
    #: The server has versions this computer hasn't pulled yet.
    server_has_new: bool = False
    #: Your pushes in this project waiting for a lead (``GET /conflicts`` rows).
    waiting: tuple[dict, ...] = ()
    task_folders: dict[str, str] = field(default_factory=dict)

    @property
    def set_up(self) -> bool:
        return self.folder is not None


@dataclass
class _Context:
    """What a background job needs, read on the main thread beforehand. Each
    job has its own copy; ``_set_up`` fills in ``folder`` once it has made it."""

    project: dict
    root: Path | None
    folder: Path | None
    me: dict


class ProjectFilesViewModel(QObject):
    """The project files behind the Files tab. Display lives in ProjectFilesPanel."""

    changed = Signal()
    busy_changed = Signal(bool)
    error_changed = Signal(str)
    #: A message about what just happened ("Pushed: ..."); "" clears it.
    notice_changed = Signal(str)
    #: An earlier version was saved to this path, ready to open.
    file_ready = Signal(str)

    def __init__(
        self,
        session: Session,
        runner: BackgroundRunner | None = None,
        settings: QSettings | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self._runner = runner or BackgroundRunner(self)
        self.settings = settings or QSettings("Kairos", "KairosClient")
        self.project: dict | None = None
        self.state = FilesState()
        self.loaded = False
        self._busy = False
        self._me = dict(session.user)
        self._scratch: Path | None = None

    # ----------------------------------------------------------- settings

    def _key(self, *parts: object) -> str:
        return "/".join(["files", self.session.settings_key, *map(str, parts)])

    @property
    def root(self) -> Path | None:
        """Where this server's project folders go on this computer."""
        value = self.settings.value(self._key("root"))
        return Path(value) if value else None

    def _folder_for(self, project_id: int) -> Path | None:
        value = self.settings.value(self._key("projects", project_id))
        return Path(value) if value else None

    def _context(self) -> _Context:
        assert self.project is not None
        return _Context(
            project=dict(self.project),
            root=self.root,
            folder=self._folder_for(self.project["id"]),
            me=dict(self._me),
        )

    @property
    def busy(self) -> bool:
        return self._busy

    # ------------------------------------------------------------- actions

    def set_project(self, project: dict | None) -> None:
        """Show ``project``'s files (None: no project chosen). Nothing is loaded
        until ``refresh``: the screen calls it while the Files tab is showing."""
        if (project or {}).get("id") == (self.project or {}).get("id"):
            self.project = project
            return
        self.project = project
        self.state = FilesState(project_id=project["id"] if project else None)
        self.loaded = False
        self.notice_changed.emit("")
        self.error_changed.emit("")
        self.changed.emit()

    def refresh(self) -> None:
        """Look again at the folder and the server."""
        self._run(lambda client, ctx: None)

    def choose_root(self, folder: str) -> None:
        """Keep this server's project folders under ``folder`` from now on."""
        if not folder:
            return
        self.settings.setValue(self._key("root"), str(Path(folder)))
        self.refresh()

    def set_up(self) -> None:
        """Make this project's folder under the root and pull everything into it."""
        if self.project is None or self.root is None:
            return
        self._run(_set_up)

    def save_version(self, message: str) -> None:
        """Save every change in the folder as a new version."""
        self._run(lambda client, ctx: _save(ctx, message))

    def pull(self, save_first: str | None = None) -> None:
        """Bring in the server's newer versions. With ``save_first``, unsaved
        changes are saved as a version (with that message) first."""
        self._run(lambda client, ctx: _pull(client, ctx, save_first))

    def push(self, save_first: str | None = None) -> None:
        """Send the versions the server hasn't got (saving changes first, as with pull)."""
        self._run(lambda client, ctx: _push(client, ctx, save_first))

    def restore(self, version: Version, path: str | None) -> None:
        """Bring back ``path`` (a file or folder; None: everything) as it was in
        ``version``, as a new version."""
        what = path or "everything"
        message = f"Restored {what} to the version from {_when(version.when)}"
        self._run(lambda client, ctx: _restore(ctx, version.oid, path, message))

    def open_version(self, version: Version, path: str) -> None:
        """Save ``path`` as it was in ``version`` to a scratch folder, then
        ``file_ready`` -- to open it without changing anything."""
        folder = self.state.folder
        if folder is None:
            return
        if self._scratch is None:
            self._scratch = Path(tempfile.mkdtemp(prefix="kairos-versions-"))
        stamp = version.when.astimezone().strftime("%Y-%m-%d %H%M")
        dest = self._scratch / f"{stamp} {version.oid[:7]}" / Path(path).name
        repo = LocalProjectRepo(folder)
        self._runner.run(
            lambda: str(repo.export_version(version.oid, path, dest)),
            on_success=self.file_ready.emit,
            on_error=self.error_changed.emit,
        )

    def task_folder(self, task_id: int) -> Path | None:
        """The folder for ``task_id`` on this computer, if its files are here
        (works before the Files tab has been opened, too)."""
        folder = self.state.folder
        if folder is None and self.project is not None:
            folder = self._folder_for(self.project["id"])
        if folder is None or find_git() is None:
            return None
        return LocalProjectRepo(folder).task_folder(task_id)

    def has_unsaved_changes(self) -> bool:
        """True if the folder has changes not saved as a version (looked at now:
        a quick, local check, so the question before a pull or push is right
        even if the tab hasn't refreshed since the files were edited)."""
        folder = self.state.folder
        if folder is None or find_git() is None:
            return False
        try:
            return LocalProjectRepo(folder).has_changes()
        except LocalRepoError:
            return bool(self.state.changes)

    @property
    def has_local_copy(self) -> bool:
        """True if this project's files have been put on this computer."""
        return self.project is not None and (
            self.state.folder is not None or self._folder_for(self.project["id"]) is not None
        )

    def cleanup(self) -> None:
        """Delete the scratch copies of earlier versions (on close)."""
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)
            self._scratch = None

    # --------------------------------------------------------------- jobs

    def _run(self, action: Callable[[ApiClient, _Context], str | None]) -> None:
        """Do ``action`` in the background, then look again at everything.

        ``action`` may return a message to show; it may raise ``ApiError`` or
        ``LocalRepoError`` with a message for people.
        """
        if self.project is None or self._busy:
            return
        ctx = self._context()
        client = self.session.client

        def job() -> tuple[FilesState, str | None, str | None, dict]:
            me = ctx.me
            if not me.get("email"):
                try:
                    me = client.me()
                except ApiError:
                    pass
            ctx_now = replace(ctx, me=me)
            notice, error = None, None
            try:
                notice = action(client, ctx_now)
            except (ApiError, LocalRepoError) as exc:
                error = str(exc) if isinstance(exc, LocalRepoError) else exc.message
            except GitMissing:
                error = GIT_MISSING
            state, problem = _look(client, ctx_now)
            return state, notice, error or problem, me

        self.error_changed.emit("")
        self._set_busy(True)
        self._runner.run(job, on_success=self._loaded, on_error=self._failed)

    def _loaded(self, result: tuple[FilesState, str | None, str | None, dict]) -> None:
        state, notice, error, me = result
        self._me = me
        if self.project is None or state.project_id != self.project["id"]:
            self._set_busy(False)  # the project changed meanwhile: look at the new one
            self.refresh()
            return
        if state.folder is not None:
            self.settings.setValue(self._key("projects", state.project_id), str(state.folder))
        self.state = state
        self.loaded = True
        self._set_busy(False)
        self.changed.emit()
        if notice is not None:
            self.notice_changed.emit(notice)
        if error:
            self.error_changed.emit(error)

    def _failed(self, message: str) -> None:
        self._set_busy(False)
        self.error_changed.emit(message)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.busy_changed.emit(busy)


# ---------------------------------------------------- the work (off the UI thread)


def _when(moment: datetime) -> str:
    return moment.astimezone().strftime("%b %d, %Y %H:%M")


def _repo(ctx: _Context) -> LocalProjectRepo:
    if ctx.folder is None:
        raise LocalRepoError("Get the project files first.")
    repo = LocalProjectRepo(ctx.folder)
    if not repo.exists():
        raise LocalRepoError(f"{ctx.folder} isn't there any more. Get the project files again.")
    return repo


def _look(client: ApiClient, ctx: _Context) -> tuple[FilesState, str | None]:
    """Everything the tab shows, as it is now, and any problem finding it out."""
    project_id = ctx.project["id"]
    state = FilesState(project_id=project_id, root=ctx.root, git_on_computer=find_git() is not None)
    problem = None
    try:
        info = client.get_project_files(project_id)
        state = replace(
            state,
            git_on_server=info["git_available"],
            files_id=info["files_id"],
            server_head=info["head"],
            task_folders=info["task_folders"],
        )
        mine = [
            c
            for c in client.list_conflicts()
            if c["project_id"] == project_id and c["submitted_by"]["id"] == ctx.me.get("id")
        ]
        state = replace(state, waiting=tuple(mine))
    except ApiError as exc:
        problem = exc.message
    if not state.git_on_computer or ctx.folder is None:
        return state, problem
    repo = LocalProjectRepo(ctx.folder)
    try:
        if not repo.exists() or (state.files_id and repo.files_id() != state.files_id):
            return state, problem  # not this project's files (moved, or another project)
        origin = repo.origin()
        ahead, _behind = repo.ahead_behind()
        known = {v.oid for v in repo.history(limit=1000)} | ({origin} if origin else set())
        state = replace(
            state,
            folder=ctx.folder,
            changes=tuple(repo.status()),
            history=tuple(repo.history()),
            ahead=ahead,
            server_has_new=bool(state.server_head) and state.server_head not in known,
        )
    except LocalRepoError as exc:
        problem = problem or str(exc)
    return state, problem


def _free_folder(root: Path, name: str) -> Path:
    """``root/name``, or ``root/name (2)``... if that is taken by something else."""
    candidate, n = root / name, 2
    while candidate.exists() and any(candidate.iterdir()):
        candidate, n = root / f"{name} ({n})", n + 1
    return candidate


def _set_up(client: ApiClient, ctx: _Context) -> str:
    """Make the project's folder and pull everything into it."""
    if ctx.root is None:
        raise LocalRepoError("Choose a folder for project files first.")
    project = ctx.project
    info = client.get_project_files(project["id"])
    if not info["git_available"]:
        raise LocalRepoError(
            "The computer hosting Kairos doesn't have Git installed, so project files "
            "aren't available yet. Ask the person hosting to install it (git-scm.com)."
        )
    folder = _free_folder(ctx.root, project_folder_name(project["name"], project["id"]))
    repo = LocalProjectRepo(folder)
    repo.create(info["files_id"], ctx.me.get("name") or "Kairos user", ctx.me.get("email") or "")
    # Remembered from here on (``_loaded`` saves it), so if the download below
    # fails, Pull fills this folder later instead of a second one being made.
    ctx.folder = folder
    with tempfile.TemporaryDirectory(prefix="kairos-pull-") as scratch:
        bundle = Path(scratch) / "project.bundle"
        if client.download_project_bundle(project["id"], None, bundle):
            repo.take_bundle(bundle)
    repo.merge_origin()
    return f"The project's files are in {folder}."


def _save(ctx: _Context, message: str) -> str:
    repo = _repo(ctx)
    if repo.save_version(message) is None:
        return "Nothing has changed since the last version."
    return "Saved a new version on this computer. Push to share it."


def _save_first(repo: LocalProjectRepo, save_first: str | None) -> None:
    if repo.has_changes():
        if save_first is None:
            raise LocalRepoError("Save a version of your changes first.")
        repo.save_version(save_first)


def _take_server_versions(client: ApiClient, ctx: _Context, repo: LocalProjectRepo) -> None:
    with tempfile.TemporaryDirectory(prefix="kairos-pull-") as scratch:
        bundle = Path(scratch) / "project.bundle"
        if client.download_project_bundle(ctx.project["id"], repo.origin(), bundle):
            repo.take_bundle(bundle)


def _pull(client: ApiClient, ctx: _Context, save_first: str | None) -> str:
    repo = _repo(ctx)
    _save_first(repo, save_first)
    _take_server_versions(client, ctx, repo)
    outcome = repo.merge_origin()
    if outcome.outcome == "up_to_date":
        return "You already have everything on the server."
    if outcome.outcome == "fast_forward":
        return "Pulled: you have the latest versions."
    if outcome.outcome == "merged":
        return "Pulled and combined with your own new versions. Push to share the result."
    files = ", ".join(outcome.files)
    return (
        f"You and someone else both changed {files}. Nothing was changed here. Push your "
        "versions, and the team's lead (or the project's lead) will choose which to keep."
    )


def _push(client: ApiClient, ctx: _Context, save_first: str | None) -> str:
    repo = _repo(ctx)
    _save_first(repo, save_first)
    with tempfile.TemporaryDirectory(prefix="kairos-push-") as scratch:
        bundle = Path(scratch) / "push.bundle"
        if not repo.bundle_for_push(bundle):
            return "Nothing new to push: the server has all your versions."
        result = client.push_project_bundle(ctx.project["id"], bundle)
    outcome = result["outcome"]
    if outcome == "fast_forward":
        repo.record_pushed(result["head"])
        return "Pushed: your versions are on the server."
    if outcome == "merged":
        _take_server_versions(client, ctx, repo)
        repo.merge_origin()
        return "Pushed, and combined with changes others made to other files."
    if outcome == "up_to_date":
        return "The server already has these versions."
    files = ", ".join(result["conflict_paths"])
    return (
        f"Someone else changed {files} too. Your versions are waiting for the team's lead "
        "(or the project's lead) to choose which to keep. Nothing was overwritten."
    )


def _restore(ctx: _Context, commit: str, path: str | None, message: str) -> str:
    repo = _repo(ctx)
    if repo.restore(commit, path, message) is None:
        return "That's already how the files are."
    return "Restored as a new version on this computer. Push to share it."
