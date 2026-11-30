"""The Conflicts page, without any widgets (2026-11-28).

When someone pushes project files and a file they changed was also changed by
someone else, nothing is overwritten: the push waits here for the team's
lead, the project's lead or an admin (server/services/conflict_service.py).
They pick a waiting push, compare each file's two versions -- side by side as
the documents look, or as page pictures -- and choose per file: keep the
current version, keep the incoming one, or keep both. "Apply decisions"
puts the result on the server for everyone's next pull.

The person who pushed sees their own waiting pushes here too, read-only.

Listing, opening and deciding share one busy flag (``busy``). Comparisons,
page pictures and downloads of a version run alongside, each tagged with the
conflict it was for, so a slow LibreOffice conversion never blocks choosing
and a late answer for another conflict is dropped.
"""

import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from PySide6.QtCore import QObject, Signal

from client.api_client import ApiClient
from client.viewmodels.background import BackgroundRunner
from client.viewmodels.session import Session

KEEP_CURRENT, KEEP_INCOMING, KEEP_BOTH = "current", "incoming", "both"


def first_name(user: dict | None) -> str:
    """How a person is named on buttons ("Keep Max's version")."""
    name = ((user or {}).get("name") or "").strip()
    return name.split()[0] if name else "their"


class ConflictsViewModel(QObject):
    """Waiting pushes, the chosen one's files, and the decisions made so far."""

    changed = Signal()
    busy_changed = Signal(bool)
    error_changed = Signal(str)
    #: What just happened ("Done: ..."); "" clears it.
    notice_changed = Signal(str)
    #: How many conflicts are waiting for *you* to choose (for the menu).
    count_changed = Signal(int)
    #: A file's comparison has arrived (its path).
    comparison_ready = Signal(str)
    #: A file's page pictures: path, current PDF, incoming PDF ("" where that
    #: version doesn't exist).
    pages_ready = Signal(str, str, str)
    #: A file's two versions saved to disk (images): path, current, incoming.
    images_ready = Signal(str, str, str)
    #: One version saved to disk, ready to open in its own program.
    file_ready = Signal(str)

    def __init__(
        self,
        session: Session,
        runner: BackgroundRunner | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self._runner = runner or BackgroundRunner(self)
        self.conflicts: list[dict] = []
        #: The chosen conflict, as ``GET /conflicts/{id}`` last described it.
        self.detail: dict | None = None
        #: path -> KEEP_CURRENT / KEEP_INCOMING / KEEP_BOTH.
        self.choices: dict[str, str] = {}
        #: path -> the comparison (``GET /conflicts/{id}/compare``).
        self.comparisons: dict[str, dict] = {}
        self.loaded = False
        self._busy = False
        self._selected_id: int | None = None
        self._scratch: Path | None = None
        #: (conflict id, what, path) jobs running alongside, so each runs once.
        self._side_jobs: set[tuple[int, str, str]] = set()

    # ------------------------------------------------------------ reading

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def selected_id(self) -> int | None:
        return self._selected_id

    @property
    def waiting_for_me(self) -> list[dict]:
        """Conflicts the signed-in person may decide."""
        return [c for c in self.conflicts if c["can_resolve"]]

    @property
    def my_waiting(self) -> list[dict]:
        """The signed-in person's own pushes, waiting for someone else."""
        return [c for c in self.conflicts if not c["can_resolve"]]

    @property
    def can_resolve(self) -> bool:
        return bool(self.detail and self.detail["can_resolve"])

    @property
    def submitter_name(self) -> str:
        """The first name of whoever pushed the chosen conflict."""
        return first_name((self.detail or {}).get("submitted_by"))

    def file(self, path: str) -> dict | None:
        """One of the chosen conflict's files."""
        return next((f for f in (self.detail or {}).get("files", []) if f["path"] == path), None)

    @property
    def all_chosen(self) -> bool:
        files = (self.detail or {}).get("files", [])
        return bool(files) and all(f["path"] in self.choices for f in files)

    def _scratch_folder(self, *parts: str) -> Path:
        if self._scratch is None:
            self._scratch = Path(tempfile.mkdtemp(prefix="kairos-conflicts-"))
        folder = self._scratch.joinpath(*parts)
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    # ------------------------------------------------- listing and choosing

    def refresh(self) -> None:
        """Look again at the waiting conflicts (and the chosen one)."""
        selected = self._selected_id

        def job(client: ApiClient) -> tuple[list[dict], dict | None]:
            conflicts = client.list_conflicts()
            detail = None
            if selected is not None and any(c["id"] == selected for c in conflicts):
                detail = client.get_conflict(selected)
            return conflicts, detail

        self._run(job, self._loaded)

    def select(self, conflict_id: int | None) -> None:
        """Open another conflict (None: none)."""
        if conflict_id == self._selected_id:
            return
        self._selected_id = conflict_id
        self.detail = None
        self.choices = {}
        self.comparisons = {}
        self.notice_changed.emit("")
        self.changed.emit()
        self._load_selected()

    def _load_selected(self) -> None:
        """Fetch the chosen conflict if it isn't loaded yet. While another job is
        running this does nothing; ``_loaded`` calls it again afterwards, so a
        click during a refresh isn't lost."""
        conflict_id = self._selected_id
        if conflict_id is None or self._busy:
            return
        if self.detail is not None and self.detail["id"] == conflict_id:
            return
        self._run(lambda client: (None, client.get_conflict(conflict_id)), self._loaded)

    def choose(self, path: str, keep: str) -> None:
        """Decide what to keep for one file (applied only with ``apply``)."""
        if self.file(path) is not None and keep in (KEEP_CURRENT, KEEP_INCOMING, KEEP_BOTH):
            self.choices[path] = keep
            self.changed.emit()

    def apply(self) -> None:
        """Put the decisions on the server."""
        if self.detail is None or not self.all_chosen or not self.can_resolve:
            return
        conflict_id = self.detail["id"]
        choices = [
            {
                "path": f["path"],
                "keep": self.choices[f["path"]],
                "current_oid": f["current"]["oid"] if f["current"] else None,
                "incoming_oid": f["incoming"]["oid"] if f["incoming"] else None,
            }
            for f in self.detail["files"]
        ]
        who = self.submitter_name

        def job(client: ApiClient) -> tuple[list[dict], dict | None, str]:
            result = client.resolve_conflict(conflict_id, choices)
            saved = "".join(
                f'\n{who}\'s "{old}" was saved as "{new}".'
                for old, new in result["saved_as"].items()
            )
            return client.list_conflicts(), None, saved

        def done(result: tuple[list[dict], dict | None, str]) -> None:
            conflicts, _detail, saved = result
            self._selected_id = None
            self.choices = {}
            self.comparisons = {}
            self._loaded((conflicts, None))
            self.notice_changed.emit(
                "Done: the result is on the server, and everyone gets it on their next pull."
                + saved
            )

        self._run(job, done)

    # --------------------------------------------------- jobs, one at a time

    def _run(self, action: Callable[[ApiClient], Any], on_success: Callable[[Any], None]) -> None:
        if self._busy:
            return
        client = self.session.client
        self.error_changed.emit("")
        self._set_busy(True)

        def success(result: Any) -> None:
            self._set_busy(False)
            on_success(result)

        self._runner.run(lambda: action(client), on_success=success, on_error=self._failed)

    def _loaded(self, result: tuple[list[dict] | None, dict | None]) -> None:
        conflicts, detail = result
        if conflicts is not None:
            self.conflicts = conflicts
            self.loaded = True
            self.count_changed.emit(len(self.waiting_for_me))
            if self._selected_id is not None and not any(
                c["id"] == self._selected_id for c in conflicts
            ):
                # Decided (or replaced by a newer push) meanwhile.
                self._selected_id, self.choices, self.comparisons = None, {}, {}
        if detail is not None and detail["id"] == self._selected_id:
            self._keep_still_valid(detail)
            self.detail = detail
        elif self._selected_id is None:
            self.detail = None
        self.changed.emit()
        self._load_selected()

    def _keep_still_valid(self, detail: dict) -> None:
        """Keep choices and comparisons only for files whose versions haven't
        changed since (someone may have pushed meanwhile)."""
        if self.detail is None or self.detail["id"] != detail["id"]:
            return
        before = {f["path"]: _versions(f) for f in self.detail["files"]}
        now = {f["path"]: _versions(f) for f in detail["files"]}
        for path in list(self.choices):
            if before.get(path) != now.get(path):
                self.choices.pop(path)
                self.comparisons.pop(path, None)

    def _failed(self, message: str) -> None:
        self._set_busy(False)
        self.error_changed.emit(message)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.busy_changed.emit(busy)

    # -------------------------------------------- comparing, alongside

    def _side_job(
        self, what: str, path: str, action: Callable[[ApiClient], Any], deliver: Callable
    ) -> None:
        if self.detail is None:
            return
        conflict_id = self.detail["id"]
        key = (conflict_id, what, path)
        if key in self._side_jobs:
            return
        self._side_jobs.add(key)
        client = self.session.client

        def success(result: Any) -> None:
            self._side_jobs.discard(key)
            if self.detail is not None and self.detail["id"] == conflict_id:
                deliver(result)

        def failure(message: str) -> None:
            self._side_jobs.discard(key)
            if self.detail is not None and self.detail["id"] == conflict_id:
                self.error_changed.emit(message)

        self._runner.run(lambda: action(client), on_success=success, on_error=failure)

    def is_loading(self, what: str, path: str) -> bool:
        """True while a comparison ("compare"), page pictures ("pages") or
        images ("images") for ``path`` are on their way."""
        return self.detail is not None and (self.detail["id"], what, path) in self._side_jobs

    def compare(self, path: str) -> None:
        """Fetch the comparison of ``path``'s two versions (once)."""
        if path in self.comparisons:
            self.comparison_ready.emit(path)
            return
        conflict_id = (self.detail or {}).get("id")

        def deliver(result: dict) -> None:
            self.comparisons[path] = result
            self.comparison_ready.emit(path)

        self._side_job(
            "compare", path, lambda client: client.compare_conflict_file(conflict_id, path), deliver
        )

    def _both_versions(self, what: str, path: str, fetch: Callable, ready: Signal) -> None:
        """Save each existing version of ``path`` with ``fetch``, then ``ready``."""
        file = self.file(path)
        if file is None:
            return
        conflict_id = self.detail["id"]
        folder = self._scratch_folder(str(conflict_id), what)
        name = PurePosixPath(path).name

        def job(client: ApiClient) -> tuple[str, str]:
            saved = []
            for side in ("current", "incoming"):
                if file[side] is None:
                    saved.append("")
                    continue
                dest = folder / side / (name if what == "images" else f"{name}.pdf")
                dest.parent.mkdir(parents=True, exist_ok=True)
                fetch(client, conflict_id, side, path, dest)
                saved.append(str(dest))
            return saved[0], saved[1]

        self._side_job(what, path, job, lambda saved: ready.emit(path, *saved))

    def load_pages(self, path: str) -> None:
        """Fetch both versions of ``path`` as page pictures (PDFs)."""
        self._both_versions(
            "pages",
            path,
            lambda client, *args: client.download_conflict_pages(*args),
            self.pages_ready,
        )

    def load_images(self, path: str) -> None:
        """Fetch both versions of an image."""
        self._both_versions(
            "images",
            path,
            lambda client, *args: client.download_conflict_file(*args),
            self.images_ready,
        )

    def open_version(self, path: str, side: str) -> None:
        """Save one version of ``path`` to disk, then ``file_ready`` to open it."""
        file = self.file(path)
        if file is None or file.get(side) is None:
            return
        conflict_id = self.detail["id"]
        label = "current" if side == KEEP_CURRENT else f"{self.submitter_name}'s"
        dest = self._scratch_folder(str(conflict_id), f"open-{side}") / (
            f"{PurePosixPath(path).stem} ({label} version){PurePosixPath(path).suffix}"
        )

        def job(client: ApiClient) -> str:
            client.download_conflict_file(conflict_id, side, path, dest)
            return str(dest)

        self._side_job(f"open-{side}", path, job, self.file_ready.emit)

    def cleanup(self) -> None:
        """Delete the downloaded versions (on close)."""
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)
            self._scratch = None


def _versions(file: dict) -> tuple[str | None, str | None]:
    return (
        file["current"]["oid"] if file["current"] else None,
        file["incoming"]["oid"] if file["incoming"] else None,
    )
