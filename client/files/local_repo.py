"""Someone's own copy of a project's files: a real git repository (2026-11-28).

Each project's files live in a folder on the person's computer (under the
root folder they chose), which is a full git repository: they can save
versions (commits) there, even with the server off, see every version, and
bring back any earlier one. Push and pull move versions to and from the
server's copy as git *bundles* over the app's usual connection
(client/viewmodels/project_files_viewmodel.py); this module only ever talks
to git on this computer.

Needs the git program (2.28 or newer); ``find_git`` says whether it is
there. Every command runs with a list of arguments (no shell), a time limit,
no prompts, none of the person's own git settings or hooks (so a personal
setup can't change how Kairos's copies behave), and -- on Windows -- no
console window popping up.

Nothing here ever throws versions away: "restore" brings old files back as
a *new* version, a pull that can't be combined is backed out completely,
and the folder is never left half-merged.
"""

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from shared.file_names import safe_folder_name

#: ``git init --initial-branch`` arrived in 2.28.
MIN_GIT_VERSION = (2, 28)
#: Seconds one git command may take (a big pull writes a lot of files).
TIMEOUT_SECONDS = 300
#: The server's copy, as last pulled or pushed.
ORIGIN = "refs/remotes/origin/main"
MAIN = "refs/heads/main"
#: Kairos's own bookkeeping folder inside every project's files.
KAIROS_DIR = ".kairos"
FOLDERS_FILE = f"{KAIROS_DIR}/folders.json"
_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class GitMissing(Exception):
    """git isn't installed on this computer (or is too old)."""


class LocalRepoError(Exception):
    """Something went wrong, with a message for people."""


class UnsavedChanges(LocalRepoError):
    """There are changes that need saving as a version first."""


#: git's messages that mean a file is open in another program (Windows locks
#: open files), and what to tell people instead.
_LOCKED_FILE_HINTS = (
    "permission denied",
    "unable to unlink",
    "deletion of directory",
    "unable to create file",
    "device or resource busy",
)
LOCKED_FILE = (
    "A file in this project is open in another program (for example Word or Excel). "
    "Close it and try again."
)
_OVERWRITE_HINTS = ("would be overwritten", "untracked working tree files")
OVERWRITE = (
    "Some files on this computer would be replaced. Save a version of your changes "
    "first, then try again."
)


_git_path: str | None = None
_git_checked = False


def find_git() -> str | None:
    """The git program, if a new enough one is installed (checked once)."""
    global _git_path, _git_checked
    if not _git_checked:
        found = shutil.which("git")
        _git_path = found if found and _version_ok(found) else None
        _git_checked = True
    return _git_path


def _version_ok(git: str) -> bool:
    try:
        out = subprocess.run(
            [git, "--version"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=True,
            env=_env(),
            creationflags=_NO_WINDOW,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return False
    match = re.search(r"(\d+)\.(\d+)", out)
    return bool(match) and (int(match.group(1)), int(match.group(2))) >= MIN_GIT_VERSION


#: Keeps a console window from flashing up for each command on Windows.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _stdin(data: bytes | None) -> dict:
    """What a command reads: ``data``, or nothing at all.

    Never the program's own standard input: an installed program started from
    the Start menu has none, and on Windows a command handed that missing
    input fails ("The handle is invalid").
    """
    return {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            # File names are taken literally: "*" or "?" in one is just a character.
            "GIT_LITERAL_PATHSPECS": "1",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    return env


@dataclass(frozen=True)
class Change:
    """A file changed since the last saved version: changed, new or deleted."""

    status: str
    path: str


@dataclass(frozen=True)
class Version:
    """One saved version (commit) in the history."""

    oid: str
    author: str
    email: str
    when: datetime
    message: str
    files: tuple[tuple[str, str], ...] = field(default=())


@dataclass(frozen=True)
class PullOutcome:
    """How bringing the server's versions in went.

    ``up_to_date``, ``fast_forward`` (just moved on), ``merged`` (combined
    with versions only you had; push to share the result) or ``conflict``
    (you and someone else changed ``files``; nothing changed here -- push to
    send yours to a lead to decide).
    """

    outcome: str
    files: tuple[str, ...] = ()


def project_folder_name(project_name: str, project_id: int) -> str:
    """A project's folder name on this computer."""
    return safe_folder_name(project_name, f"Project {project_id}")


class LocalProjectRepo:
    """A project's folder on this computer, and the git repository in it."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    # ------------------------------------------------------------ running git

    def _git(
        self,
        *args: str,
        ok: tuple[int, ...] = (0,),
        stdout_to: Path | None = None,
        input: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        git = find_git()
        if git is None:
            raise GitMissing
        command = [git, "-c", f"core.hooksPath={os.devnull}", "-C", str(self.folder), *args]
        try:
            if stdout_to is not None:
                with open(stdout_to, "wb") as out:
                    result = subprocess.run(
                        command,
                        stdout=out,
                        stderr=subprocess.PIPE,
                        **_stdin(input),
                        env=_env(),
                        timeout=TIMEOUT_SECONDS,
                        creationflags=_NO_WINDOW,
                        check=False,
                    )
                result.stdout = b""
            else:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    **_stdin(input),
                    env=_env(),
                    timeout=TIMEOUT_SECONDS,
                    creationflags=_NO_WINDOW,
                    check=False,
                )
        except subprocess.TimeoutExpired:
            raise LocalRepoError("git took too long. Try again.") from None
        except OSError as exc:
            raise LocalRepoError(f"Couldn't run git: {exc}") from None
        if result.returncode not in ok:
            raise LocalRepoError(_explain(result.stderr.decode("utf-8", "replace")))
        return result

    def _text(self, *args: str, ok: tuple[int, ...] = (0,)) -> str:
        return self._git(*args, ok=ok).stdout.decode("utf-8", "surrogateescape").strip()

    # --------------------------------------------------------------- setting up

    def exists(self) -> bool:
        """True if the folder holds a git repository."""
        return (self.folder / ".git").is_dir()

    def create(self, files_id: str, name: str, email: str) -> None:
        """Make the (empty) repository and its settings. The folder may exist but
        must be empty, so nothing already there gets mixed in."""
        if self.folder.exists() and any(self.folder.iterdir()):
            raise LocalRepoError(f"{self.folder} isn't empty. Choose another folder.")
        self.folder.mkdir(parents=True, exist_ok=True)
        self._git("init", "--quiet", "--initial-branch=main")
        self.configure(files_id, name, email)

    def configure(self, files_id: str, name: str, email: str) -> None:
        """Settings every Kairos copy has: who saves versions, which project this
        is, and file handling that suits documents."""
        for key, value in (
            ("user.name", name),
            ("user.email", email),
            ("kairos.filesId", files_id),
            # Documents are stored exactly as they are; never rewrite line endings.
            ("core.autocrlf", "false"),
            ("core.quotepath", "false"),
            # A link someone pushed is checked out as a plain file, never followed.
            ("core.symlinks", "false"),
            ("core.longpaths", "true"),
        ):
            self._git("config", key, value)

    def files_id(self) -> str | None:
        """Which project's files these are (``Project.files_id``), if set up."""
        if not self.exists():
            return None
        value = self._text("config", "--get", "kairos.filesId", ok=(0, 1))
        return value or None

    # ------------------------------------------------------------------ state

    def _resolve(self, ref: str) -> str | None:
        oid = self._text("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", ok=(0, 1, 128))
        return oid if _OID.fullmatch(oid) else None

    def head(self) -> str | None:
        """The latest version saved here."""
        return self._resolve("HEAD")

    def origin(self) -> str | None:
        """The server's latest version, as of the last pull or push."""
        return self._resolve(ORIGIN)

    def status(self) -> list[Change]:
        """Files changed since the last saved version."""
        out = self._git("status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
        changes = []
        fields = iter(out.split(b"\0"))
        for record in fields:
            if len(record) < 4:
                continue
            code, path = record[:2].decode(), record[3:].decode("utf-8", "surrogateescape")
            if "R" in code or "C" in code:
                next(fields, None)  # the old name of a rename
            if code == "??" or "A" in code:
                kind = "new"
            elif "D" in code:
                kind = "deleted"
            else:
                kind = "changed"
            changes.append(Change(kind, path))
        return sorted(changes, key=lambda change: change.path.casefold())

    def has_changes(self) -> bool:
        return bool(self.status())

    def ahead_behind(self) -> tuple[int, int]:
        """(versions here the server hasn't got, versions pulled but not combined)."""
        if self.head() is None or self.origin() is None:
            return (0, 0) if self.head() is None else (self._count("HEAD"), 0)
        ahead, behind = self._text(
            "rev-list", "--left-right", "--count", f"HEAD...{ORIGIN}"
        ).split()
        return int(ahead), int(behind)

    def _count(self, ref: str) -> int:
        return int(self._text("rev-list", "--count", ref))

    def task_folder(self, task_id: int) -> Path | None:
        """The folder for ``task_id`` in these files, if it is there."""
        try:
            record = json.loads((self.folder / FOLDERS_FILE).read_text("utf-8"))
            name = record["tasks"][str(task_id)]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        path = self.folder / name
        return path if path.is_dir() else None

    # ---------------------------------------------------------------- versions

    def save_version(self, message: str) -> str | None:
        """Save every change as a new version. None if there was nothing to save."""
        if not self.has_changes():
            return None
        self._git("add", "--all")
        self._git("commit", "--quiet", "--no-verify", "-m", message.strip() or "Saved changes")
        return self.head()

    def history(self, path: str | None = None, limit: int = 300) -> list[Version]:
        """Saved versions, newest first, each with the files it changed.

        With ``path`` (a file or folder), only versions that changed it.
        """
        if self.head() is None:
            return []
        args = [
            "log",
            f"--max-count={limit}",
            "--no-renames",
            "--name-status",
            "-z",
            "--format=%x1e%H%x1f%an%x1f%ae%x1f%at%x1f%s%x1f",
        ]
        if path:
            args += ["--full-history", "--", path]
        out = self._git(*args).stdout.decode("utf-8", "surrogateescape")
        versions = []
        for record in out.split("\x1e"):
            if not record.strip("\0\n"):
                continue
            oid, author, email, when, message, rest = record.split("\x1f", 5)
            tokens = [t.strip("\n") for t in rest.split("\0")]
            tokens = [t for t in tokens if t]
            files = []
            for status, file_path in zip(tokens[::2], tokens[1::2], strict=False):
                files.append((_STATUS_WORDS.get(status[:1], "changed"), file_path))
            versions.append(
                Version(
                    oid,
                    author,
                    email,
                    datetime.fromtimestamp(int(when), UTC),
                    message,
                    tuple(files),
                )
            )
        return versions

    def export_version(self, commit: str, path: str, dest: Path) -> Path:
        """Write ``path`` as it was in version ``commit`` to ``dest`` (to open it)."""
        if not _OID.fullmatch(commit):
            raise LocalRepoError("That isn't a version of these files.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._git("cat-file", "blob", f"{commit}:{path}", stdout_to=dest)
        return dest

    def restore(self, commit: str, path: str | None, message: str) -> str | None:
        """Bring back ``path`` (a file or folder; None: everything) as it was in
        version ``commit``, as a new version. Returns it, or None if nothing changed.

        Kairos's own ``.kairos`` folder always stays as it is now.
        """
        if not _OID.fullmatch(commit):
            raise LocalRepoError("That isn't a version of these files.")
        if self.has_changes():
            raise UnsavedChanges("Save a version of your changes before restoring.")
        self._git("restore", f"--source={commit}", "--staged", "--worktree", "--", path or ".")
        if path is None or path == KAIROS_DIR or path.startswith(f"{KAIROS_DIR}/"):
            self._git("restore", "--source=HEAD", "--staged", "--worktree", "--", KAIROS_DIR)
        return self.save_version(message)

    # -------------------------------------------------------- server's versions

    def bundle_for_push(self, dest: Path) -> bool:
        """Write the versions the server hasn't got to ``dest``. False if none."""
        if self.head() is None:
            return False
        origin = self.origin()
        if origin is not None and self._text("rev-list", "--count", f"{origin}..HEAD") == "0":
            return False
        args = ["bundle", "create", "--quiet", str(dest), "main"]
        if origin is not None:
            args.append(f"^{origin}")
        self._git(*args)
        return True

    def take_bundle(self, bundle: Path) -> None:
        """Take in versions from the server (a pulled bundle)."""
        self._git("bundle", "verify", "--quiet", str(bundle))
        self._git("fetch", "--quiet", "--no-tags", str(bundle), f"+{MAIN}:{ORIGIN}")

    def record_pushed(self, head: str) -> None:
        """The server took this copy's versions as they are: remember that."""
        if not _OID.fullmatch(head):
            raise LocalRepoError("The server sent back something unexpected.")
        self._git("update-ref", ORIGIN, head)

    def merge_origin(self) -> PullOutcome:
        """Bring the server's versions (already taken in) into the folder."""
        origin = self.origin()
        if origin is None:
            return PullOutcome("up_to_date")
        if self.has_changes():
            raise UnsavedChanges("Save a version of your changes before pulling.")
        head = self.head()
        if head is not None and self._is_ancestor(origin, head):
            return PullOutcome("up_to_date")
        if head is None or self._is_ancestor(head, origin):
            self._git("merge", "--quiet", "--ff-only", ORIGIN)
            return PullOutcome("fast_forward")
        result = self._git(
            "merge",
            "--quiet",
            "--no-verify",
            "--no-edit",
            "-m",
            "Combined my changes with others' changes",
            ORIGIN,
            ok=(0, 1),
        )
        if result.returncode == 0:
            return PullOutcome("merged")
        conflicted = self._text("diff", "--name-only", "-z", "--diff-filter=U").split("\0")
        self._git("merge", "--abort", ok=(0, 128))
        files = tuple(sorted(f for f in conflicted if f))
        if not files:  # failed for another reason; git said why
            raise LocalRepoError(_explain(result.stderr.decode("utf-8", "replace")))
        return PullOutcome("conflict", files)

    def _is_ancestor(self, older: str, newer: str) -> bool:
        return self._git("merge-base", "--is-ancestor", older, newer, ok=(0, 1)).returncode == 0


_STATUS_WORDS = {"A": "added", "M": "changed", "D": "deleted", "T": "changed"}


def _explain(stderr: str) -> str:
    """git's complaint, as something people can act on."""
    lowered = stderr.lower()
    if any(hint in lowered for hint in _LOCKED_FILE_HINTS):
        return LOCKED_FILE
    if any(hint in lowered for hint in _OVERWRITE_HINTS):
        return OVERWRITE
    first = stderr.strip().splitlines()[-1] if stderr.strip() else "git failed"
    return f"Something went wrong with the files on this computer: {first.removeprefix('fatal: ')}"
