"""Runs git for the server's project file repositories (decided 2026-11-28).

Each project's files live in one *bare* git repository on the hosting
computer (``project_files_service`` says where). Bare means there is no
working folder on the server: files exist only as git objects, and the server
never checks anything out, so nothing a client sends is ever unpacked onto
the host's disk as real files. Clients send and receive whole commits as git
*bundles* (single files git can read) over the app's existing HTTPS
connection and sign-in -- no git network protocol, so git needs no password
or certificate setup of its own.

Everything goes through ``run``: a list of arguments (never a shell), a time
limit, and an environment that ignores the hosting computer's own git setup
(``GIT_CONFIG_NOSYSTEM``/``GIT_CONFIG_GLOBAL``) and never prompts. Hooks are
switched off, and every object fetched from a client is checked by git
(``fetch.fsckObjects``), which refuses things like a path named ``.git`` or
``../x``. Commit ids that come from a client are checked against ``OID``
before they reach a command line.

This module knows nothing about projects, users or permissions; that is
``project_files_service`` and ``conflict_service``.

Needs the git program, version 2.38 or newer (``merge-tree --write-tree``).
Without it, ``require_git`` raises ``GitUnavailable`` and the routes answer
503 with a message saying to install it -- the rest of the app is unaffected.
"""

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

#: ``merge-tree --write-tree`` (a merge without a working folder) arrived in 2.38.
MIN_GIT_VERSION = (2, 38)

#: A full commit/object id: SHA-1 (40 hex) or SHA-256 (64 hex).
OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")

#: The one branch every project repository has.
MAIN = "refs/heads/main"

#: Seconds any single git command may take. Generous: a push can carry
#: hundreds of megabytes of documents.
TIMEOUT_SECONDS = 300

#: git's file modes for a normal file and an executable one; the only kinds
#: of entry project files may contain (no links, no sub-repositories).
REGULAR_FILE_MODES = frozenset({"100644", "100755"})
#: The mode ``update-index --index-info`` takes as "remove this path".
REMOVE = None


#: Keeps a console window from flashing up for each command on Windows.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _stdin(data: bytes | None) -> dict:
    """What a command reads: ``data``, or nothing at all.

    Never the program's own standard input: an installed program started from
    the Start menu has none, and on Windows a command handed that missing
    input fails ("The handle is invalid").
    """
    return {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}


class GitUnavailable(Exception):
    """The git program is missing from the hosting computer, or too old."""


class GitError(Exception):
    """A git command failed in a way nothing here expected (bad disk, bug)."""


class RefMoved(Exception):
    """``main`` changed between reading it and moving it on (someone pushed at
    the same moment). Nothing was changed; the caller can try again."""


class BadBundle(Exception):
    """A client sent something that isn't a usable git bundle for this repository."""


_git_path: str | None = None
_git_checked = False


def reset_cache() -> None:
    """Forget which git program was found (for tests that hide it)."""
    global _git_path, _git_checked
    _git_path, _git_checked = None, False


def _version_of(git: str) -> tuple[int, int] | None:
    """``(major, minor)`` of the git at ``git``, or None if it can't be run."""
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
        return None
    match = re.search(r"(\d+)\.(\d+)", out)
    return (int(match.group(1)), int(match.group(2))) if match else None


def find_git() -> str | None:
    """The git program to use, if one new enough is installed (checked once)."""
    global _git_path, _git_checked
    if not _git_checked:
        found = shutil.which("git")
        version = _version_of(found) if found else None
        _git_path = found if version is not None and version >= MIN_GIT_VERSION else None
        _git_checked = True
    return _git_path


def require_git() -> str:
    """The git program, or ``GitUnavailable``."""
    git = find_git()
    if git is None:
        raise GitUnavailable
    return git


def _env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment every git command runs in: none of the host's own git
    settings or variables, English messages, no prompts."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    if extra:
        env.update(extra)
    return env


def run(
    repo: Path | None,
    *args: str,
    input: bytes | None = None,
    stdout_to: Path | None = None,
    env: Mapping[str, str] | None = None,
    ok_codes: Iterable[int] = (0,),
) -> subprocess.CompletedProcess[bytes]:
    """Run one git command against the bare repository ``repo``.

    ``stdout_to`` streams the output into a file instead of memory (blobs,
    bundles). An exit code outside ``ok_codes`` raises ``GitError`` carrying
    git's message, which callers log rather than show (it names paths on the
    host).
    """
    command = [
        require_git(),
        # The server's own folder: never refuse it over who owns the files
        # (a common false alarm on Windows and network drives).
        "-c",
        "safe.directory=*",
        "-c",
        f"core.hooksPath={os.devnull}",
    ]
    if repo is not None:
        command += ["--git-dir", str(repo)]
    command += list(args)
    try:
        if stdout_to is not None:
            with open(stdout_to, "wb") as out:
                result = subprocess.run(
                    command,
                    **_stdin(input),
                    creationflags=_NO_WINDOW,
                    stdout=out,
                    stderr=subprocess.PIPE,
                    env=_env(env),
                    timeout=TIMEOUT_SECONDS,
                    check=False,
                )
            result.stdout = b""
        else:
            result = subprocess.run(
                command,
                **_stdin(input),
                creationflags=_NO_WINDOW,
                capture_output=True,
                env=_env(env),
                timeout=TIMEOUT_SECONDS,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} took longer than {TIMEOUT_SECONDS}s") from exc
    except OSError as exc:
        raise GitError(f"couldn't run git: {exc}") from exc
    if result.returncode not in tuple(ok_codes):
        message = result.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {args[0]} failed ({result.returncode}): {message}")
    return result


def _text(result: subprocess.CompletedProcess[bytes]) -> str:
    """A command's output as text, without the final newline."""
    return result.stdout.decode("utf-8", "surrogateescape").strip()


# ------------------------------------------------------------------ repository


def init_repo(repo: Path) -> None:
    """Create an empty bare repository at ``repo`` (its parent must exist).

    ``fsckObjects``: git checks every object a client sends and refuses
    malformed ones. ``logAllRefUpdates``: every move of ``main`` is recorded
    (the reflog), so even a bad resolution can be undone by hand.
    """
    run(None, "init", "--quiet", "--bare", "--initial-branch=main", str(repo))
    for key, value in (
        ("transfer.fsckObjects", "true"),
        ("fetch.fsckObjects", "true"),
        ("receive.fsckObjects", "true"),
        ("core.logAllRefUpdates", "always"),
    ):
        run(repo, "config", key, value)


def resolve(repo: Path, rev: str) -> str | None:
    """The commit ``rev`` names, or None if there is no such commit."""
    result = run(
        repo,
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{rev}^{{commit}}",
        ok_codes=(0, 1, 128),
    )
    oid = _text(result)
    return oid if result.returncode == 0 and OID.fullmatch(oid) else None


def head(repo: Path) -> str | None:
    """The commit ``main`` is at, or None for a repository with no commits."""
    return resolve(repo, MAIN)


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    """True if commit ``older`` is ``newer`` or comes before it in its history."""
    result = run(repo, "merge-base", "--is-ancestor", older, newer, ok_codes=(0, 1))
    return result.returncode == 0


def hash_blob(repo: Path, data: bytes) -> str:
    """Store ``data`` as a file's contents and return its id."""
    return _text(run(repo, "hash-object", "-w", "--stdin", input=data))


def read_blob(repo: Path, oid: str) -> bytes:
    """A stored file's contents (small files only; see ``save_blob``)."""
    return run(repo, "cat-file", "blob", oid).stdout


def save_blob(repo: Path, oid: str, dest: Path) -> None:
    """Write a stored file's contents to ``dest`` without holding it in memory."""
    run(repo, "cat-file", "blob", oid, stdout_to=dest)


def blob_size(repo: Path, oid: str) -> int:
    """How many bytes a stored file holds."""
    return int(_text(run(repo, "cat-file", "-s", oid)))


@dataclass(frozen=True)
class Entry:
    """One file in a commit: its git mode (e.g. "100644") and contents id."""

    mode: str
    oid: str


def list_files(repo: Path, rev: str) -> dict[str, Entry]:
    """Every file in commit ``rev``, by path ("Task A/Budget.xlsx")."""
    out = run(repo, "ls-tree", "-r", "-z", "--full-tree", rev).stdout
    files: dict[str, Entry] = {}
    for record in out.split(b"\0"):
        if not record:
            continue
        meta, _, path = record.partition(b"\t")
        mode, _kind, oid = meta.decode().split(" ")
        files[path.decode("utf-8", "surrogateescape")] = Entry(mode, oid)
    return files


def write_commit(
    repo: Path,
    parents: list[str],
    changes: Mapping[str, Entry | None],
    message: str,
    *,
    author_name: str,
    author_email: str,
    start_tree: str | None = None,
) -> str:
    """Make a commit without a working folder, and return its id.

    Starts from the files of ``start_tree`` (or the first parent), applies
    ``changes`` (path -> new entry, or ``REMOVE``/None to delete it) through a
    throwaway index file, and commits the result with ``parents``. Does not
    move ``main``; see ``update_main``.
    """
    with tempfile.TemporaryDirectory(prefix="kairos-index-") as scratch:
        index_env = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
        base = start_tree or (parents[0] if parents else None)
        if base is not None:
            run(repo, "read-tree", base, env=index_env)
        if changes:
            lines = []
            for path, entry in changes.items():
                if entry is None:
                    lines.append(f"0 {'0' * 40}\t{path}")
                else:
                    lines.append(f"{entry.mode} {entry.oid}\t{path}")
            data = "\0".join(lines).encode("utf-8", "surrogateescape") + b"\0"
            run(repo, "update-index", "-z", "--index-info", input=data, env=index_env)
        tree = _text(run(repo, "write-tree", env=index_env))
    people = {
        "GIT_AUTHOR_NAME": author_name,
        "GIT_AUTHOR_EMAIL": author_email,
        "GIT_COMMITTER_NAME": author_name,
        "GIT_COMMITTER_EMAIL": author_email,
    }
    parent_args = [arg for parent in parents for arg in ("-p", parent)]
    return _text(run(repo, "commit-tree", tree, *parent_args, input=message.encode(), env=people))


def update_main(repo: Path, new: str, old: str | None, reason: str) -> None:
    """Move ``main`` to ``new`` -- only if it is still at ``old`` (None: only if
    it doesn't exist yet). Otherwise ``RefMoved`` and nothing changes."""
    expected = old if old is not None else "0" * 40
    try:
        run(repo, "update-ref", "-m", reason, MAIN, new, expected)
    except GitError:
        if head(repo) != old:
            raise RefMoved from None
        raise


def delete_ref(repo: Path, ref: str) -> None:
    """Remove a helper ref (a received push, a parked conflict); missing is fine."""
    run(repo, "update-ref", "-d", ref, ok_codes=(0, 1, 128))


def set_ref(repo: Path, ref: str, oid: str) -> None:
    """Point a helper ref at ``oid`` (keeps that commit from ever being cleaned away)."""
    run(repo, "update-ref", ref, oid)


# --------------------------------------------------------------------- bundles


def bundle_since(repo: Path, have: str | None, dest: Path) -> bool:
    """Write the commits a client is missing to the bundle file ``dest``.

    ``have`` is the newest server commit the client already holds. If the
    server knows it (and ``main`` has moved on from it), only newer commits
    are sent; otherwise everything is. Returns False -- and writes nothing --
    when the client is already up to date.
    """
    tip = head(repo)
    if tip is None:
        raise GitError("the repository has no commits")
    if have == tip:
        return False
    args = ["bundle", "create", "--quiet", str(dest), MAIN]
    if have is not None and resolve(repo, have) and is_ancestor(repo, have, tip):
        args.append(f"^{have}")
    run(repo, *args)
    return True


def receive_bundle(repo: Path, bundle: Path, ref: str) -> str:
    """Take in a client's bundle under the helper ref ``ref`` and return the
    commit it holds. ``main`` is not touched.

    Refused (``BadBundle``) unless it is a valid bundle whose commits build on
    ones this repository already has, holding exactly one branch, ``main``.
    """
    try:
        run(repo, "bundle", "verify", "--quiet", str(bundle))
        heads = _text(run(repo, "bundle", "list-heads", str(bundle))).splitlines()
    except GitError as exc:
        raise BadBundle(str(exc)) from None
    names = [line.split(" ", 1)[1] for line in heads if " " in line]
    if names != [MAIN]:
        raise BadBundle(f"expected one branch, main; got {names}")
    try:
        run(
            repo,
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            str(bundle),
            f"+{MAIN}:{ref}",
        )
    except GitError as exc:
        raise BadBundle(str(exc)) from None
    oid = resolve(repo, ref)
    if oid is None:  # pragma: no cover - fetch just wrote it
        raise BadBundle("the bundle's branch could not be read")
    return oid


# ------------------------------------------------------------ checking a push


@dataclass(frozen=True)
class NewCommit:
    """A commit a push brings that the server didn't have."""

    oid: str
    author_email: str


def new_commits(repo: Path, tip: str, known: str) -> list[NewCommit]:
    """The commits in ``tip``'s history that aren't in ``known``'s, newest first."""
    out = _text(run(repo, "log", "--format=%H%x1f%ae", tip, f"^{known}"))
    commits = []
    for line in out.splitlines():
        oid, _, email = line.partition("\x1f")
        commits.append(NewCommit(oid, email))
    return commits


def unusual_entries(repo: Path, tip: str, known: str) -> list[str]:
    """Paths the new commits in ``tip`` (not in ``known``) add as anything but
    a regular file -- a link, or a repository inside the repository."""
    out = run(
        repo,
        "log",
        "--format=",
        "--raw",
        "-z",
        "--no-abbrev",
        "--no-renames",
        "-m",
        tip,
        f"^{known}",
    ).stdout
    found = []
    fields = iter(out.split(b"\0"))
    # Each change is ":<old mode> <new mode> <old id> <new id> <status>", then
    # its path as the next field (--no-renames: never two paths).
    for meta in fields:
        meta = meta.strip()
        if not meta.startswith(b":"):
            continue
        path = next(fields, b"")
        new_mode = meta[1:].split(b" ")[1].decode()
        if new_mode != "000000" and new_mode not in REGULAR_FILE_MODES:
            found.append(path.decode("utf-8", "surrogateescape"))
    return found


# --------------------------------------------------------------------- merging


@dataclass(frozen=True)
class ConflictedFile:
    """A file both sides changed in ways git can't combine.

    Each side is that version's entry, or None where the file doesn't exist
    (e.g. one side deleted it). ``base`` is the version both started from.
    """

    path: str
    base: Entry | None
    current: Entry | None
    incoming: Entry | None


@dataclass(frozen=True)
class MergeResult:
    """The outcome of combining two commits without a working folder.

    ``tree`` holds every file git could combine; a conflicted file's place in
    it holds the current version (binary files) or a version with conflict
    markers (text), and must be replaced by the caller's choice.
    """

    tree: str
    conflicts: list[ConflictedFile] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.conflicts


def merge(repo: Path, current: str, incoming: str) -> MergeResult:
    """Combine commits ``current`` (the server's ``main``) and ``incoming`` (a push).

    Raises ``GitError`` if they share no history at all.
    """
    result = run(
        repo,
        "merge-tree",
        "--write-tree",
        "-z",
        "--no-messages",
        current,
        incoming,
        ok_codes=(0, 1),
    )
    records = result.stdout.split(b"\0")
    tree = records[0].decode().strip()
    stages: dict[str, dict[int, Entry]] = {}
    for record in records[1:]:
        if not record:
            continue
        meta, _, path = record.partition(b"\t")
        mode, oid, stage = meta.decode().split(" ")
        name = path.decode("utf-8", "surrogateescape")
        stages.setdefault(name, {})[int(stage)] = Entry(mode, oid)
    conflicts = [
        ConflictedFile(path, by.get(1), by.get(2), by.get(3)) for path, by in stages.items()
    ]
    return MergeResult(tree=tree, conflicts=sorted(conflicts, key=lambda c: c.path))


def last_change(repo: Path, rev: str, path: str) -> tuple[str, int] | None:
    """Who last changed ``path`` in ``rev``'s history, and when (Unix time)."""
    out = _text(run(repo, "log", "-1", "--format=%an%x1f%at", rev, "--", path))
    if not out:
        return None
    name, _, when = out.partition("\x1f")
    return name, int(when)
