"""Tests for project files: task folders, pull and push (2026-11-28).

Uses real git. Each ``Clone`` is a stand-in for someone's copy on their own
computer, driven with plain git commands so these tests check the server on
its own, not the app's client code (tests/client/test_local_repo.py does that).

Fixtures (conftest.py): Lena (``lead``) leads team Alpha, Max (``member``) is
on it, Ada (``admin``) and Olga (``outsider``) are not.
"""

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from server.models.file_conflict import FileConflict
from server.models.server_settings import ServerSettings
from server.services import git_store
from server.services.git_store import Entry
from server.services.project_files_service import (
    FOLDERS_FILE,
    plan_task_folders,
    sanitize_folder_name,
)
from tests.server.conftest import Account

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git installed")


def _git(cwd: Path, *args: str, email: str = "nobody@example.com") -> str:
    """Run git in a clone, as ``email``."""
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Someone",
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": "Someone",
        "GIT_COMMITTER_EMAIL": email,
    }
    result = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, check=False, timeout=60
    )
    assert result.returncode == 0, result.stderr.decode()
    return result.stdout.decode().strip()


class Clone:
    """Someone's copy of a project, talking to the server like the app does."""

    def __init__(self, client: TestClient, account: Account, project_id: int, folder: Path):
        self.client, self.account, self.project_id, self.folder = (
            client,
            account,
            project_id,
            folder,
        )
        folder.mkdir(parents=True)
        _git(folder, "init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        return _git(self.folder, *args, email=self.account.email)

    @property
    def origin(self) -> str | None:
        try:
            return self.git("rev-parse", "--verify", "-q", "refs/remotes/origin/main")
        except AssertionError:
            return None

    def pull(self) -> int:
        """Fetch what's new and fast-forward or merge it in. Returns the HTTP status."""
        params = {"have": self.origin} if self.origin else {}
        response = self.client.get(
            f"/projects/{self.project_id}/files/bundle",
            params=params,
            headers=self.account.headers,
        )
        if response.status_code == 200:
            bundle = self.folder.parent / f"{self.folder.name}-pull.bundle"
            bundle.write_bytes(response.content)
            self.git("fetch", "-q", str(bundle), "+refs/heads/main:refs/remotes/origin/main")
            has_commits = subprocess.run(
                ["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=self.folder, check=False
            )
            if has_commits.returncode:
                self.git("reset", "-q", "--hard", "refs/remotes/origin/main")
            else:
                self.git("merge", "-q", "--no-edit", "refs/remotes/origin/main")
        return response.status_code

    def write(self, path: str, data: bytes) -> None:
        target = self.folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def commit(self, message: str = "edit") -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def bundle(self) -> Path:
        bundle = self.folder.parent / f"{self.folder.name}-push.bundle"
        args = ["bundle", "create", "-q", str(bundle), "main"]
        if self.origin:
            args.append(f"^{self.origin}")
        self.git(*args)
        return bundle

    def push(self, bundle: Path | None = None):
        bundle = bundle or self.bundle()
        with open(bundle, "rb") as f:
            response = self.client.post(
                f"/projects/{self.project_id}/files/push",
                files={"bundle": ("push.bundle", f, "application/octet-stream")},
                headers=self.account.headers,
            )
        # After "merged" the server holds a combining commit this copy hasn't
        # got yet: it arrives with the next pull, like in the app.
        if response.status_code == 200 and response.json()["outcome"] == "fast_forward":
            self.git("update-ref", "refs/remotes/origin/main", response.json()["head"])
        return response


@pytest.fixture
def project(client: TestClient, lead: Account, team: dict) -> dict:
    response = client.post(
        f"/teams/{team['id']}/projects", json={"name": "Website"}, headers=lead.headers
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def task(client: TestClient, member: Account, project: dict) -> dict:
    response = client.post(
        f"/projects/{project['id']}/tasks", json={"title": "Budget"}, headers=member.headers
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def clone(client: TestClient, tmp_path: Path, project: dict) -> Callable[[Account, str], Clone]:
    """Make someone's copy of the project (not yet pulled)."""

    def _clone(account: Account, name: str) -> Clone:
        return Clone(client, account, project["id"], tmp_path / "clones" / name)

    return _clone


def _main(db_session: Session, project: dict) -> str:
    """The commit the server's main is at, read straight from its repository."""
    settings = db_session.get(ServerSettings, 1)
    repos = Path(settings.upload_root).resolve() / "project-files"
    [repo] = list(repos.glob("*.git"))
    return git_store.head(repo)


# -------------------------------------------------------------- folder names


@pytest.mark.parametrize(
    ("title", "folder"),
    [
        ("Budget", "Budget"),
        ("Q3: plan / review?", "Q3 plan review"),
        ('a<b>c"d|e*f\\g', "a b c d e f g"),
        ("  lots   of   space  ", "lots of space"),
        ("...hidden", "hidden"),
        ("ends with dots...", "ends with dots"),
        ("CON", "_CON"),
        ("con.txt", "_con.txt"),
        ("LPT9", "_LPT9"),
        ("Console", "Console"),
        ("???", "Task 7"),
        ("x" * 200, "x" * 80),
        ("Ünïcødé ✓", "Ünïcødé ✓"),
    ],
)
def test_task_folder_names_work_on_every_computer(title: str, folder: str) -> None:
    assert sanitize_folder_name(title, 7) == folder


KEEP = Entry("100644", "e" * 40)


def _files(*paths: str) -> dict[str, Entry]:
    return {path: Entry("100644", f"{i:040x}") for i, path in enumerate(paths)}


def test_a_new_task_gets_a_folder() -> None:
    plan = plan_task_folders([(1, "Budget")], {}, _files(".gitignore"), KEEP)
    assert plan.folders == {"1": "Budget"}
    assert plan.changes == {"Budget/.keep": KEEP}


def test_a_renamed_task_takes_its_files_along() -> None:
    files = _files("Budget/a.xlsx", "Budget/sub/b.docx", "Other/c.txt")
    plan = plan_task_folders([(1, "Money")], {"1": "Budget"}, files, KEEP)
    assert plan.folders == {"1": "Money"}
    assert plan.changes == {
        "Budget/a.xlsx": None,
        "Budget/sub/b.docx": None,
        "Money/a.xlsx": files["Budget/a.xlsx"],
        "Money/sub/b.docx": files["Budget/sub/b.docx"],
    }


def test_nothing_changes_when_the_folders_already_match() -> None:
    plan = plan_task_folders([(1, "Budget")], {"1": "Budget"}, _files("Budget/a.xlsx"), KEEP)
    assert plan.changes == {} and plan.folders == {"1": "Budget"}


def test_two_tasks_with_one_name_get_two_folders() -> None:
    plan = plan_task_folders([(2, "budget"), (1, "Budget")], {}, {}, KEEP)
    assert plan.folders == {"1": "Budget", "2": "budget (2)"}


def test_a_numbered_folder_stays_numbered() -> None:
    folders = {"1": "Budget", "2": "Budget (2)"}
    files = _files("Budget/.keep", "Budget (2)/.keep")
    plan = plan_task_folders([(1, "Budget"), (2, "Budget")], folders, files, KEEP)
    assert plan.changes == {}


def test_a_deleted_tasks_folder_stays_and_keeps_its_name() -> None:
    folders = {"1": "Budget"}
    files = _files("Budget/report.docx")
    plan = plan_task_folders([(2, "Budget")], folders, files, KEEP)
    assert plan.folders == {"1": "Budget", "2": "Budget (2)"}
    assert "Budget/report.docx" not in plan.changes


def test_a_new_task_never_takes_another_tasks_folder() -> None:
    """Task 1 renamed to what task 2's folder is called: task 2 keeps it."""
    folders = {"1": "Old", "2": "Budget"}
    files = _files("Old/a.txt", "Budget/b.txt")
    plan = plan_task_folders([(1, "Budget"), (2, "Budget")], folders, files, KEEP)
    assert plan.folders["2"] == "Budget"
    assert plan.folders["1"] == "Budget (2)"


def test_a_folder_made_by_hand_is_adopted_by_a_new_task() -> None:
    plan = plan_task_folders([(1, "Budget")], {}, _files("Budget/notes.txt"), KEEP)
    assert plan.folders == {"1": "Budget"}
    assert plan.changes == {}


def test_an_emptied_task_folder_gets_its_keep_file_back() -> None:
    plan = plan_task_folders([(1, "Budget")], {"1": "Budget"}, _files(".gitignore"), KEEP)
    assert plan.changes == {"Budget/.keep": KEEP}


def test_a_rename_never_pours_into_an_existing_folder() -> None:
    folders = {"1": "Budget"}
    files = _files("Budget/a.txt", "Money/made-by-hand.txt")
    plan = plan_task_folders([(1, "Money")], folders, files, KEEP)
    assert plan.folders == {"1": "Money (2)"}


# ---------------------------------------------------------------- info, pull


def test_the_server_starts_a_repository_with_a_folder_per_task(
    client: TestClient, member: Account, project: dict, task: dict, clone
) -> None:
    body = client.get(f"/projects/{project['id']}/files", headers=member.headers).json()
    assert body["git_available"] is True
    assert body["task_folders"] == {str(task["id"]): "Budget"}

    max_copy = clone(member, "max")
    assert max_copy.pull() == 200
    assert (max_copy.folder / "Budget" / ".keep").exists()
    assert "~$*" in (max_copy.folder / ".gitignore").read_text()
    folders = json.loads((max_copy.folder / FOLDERS_FILE).read_text())
    assert folders["tasks"] == {str(task["id"]): "Budget"}
    assert max_copy.origin == body["head"]


def test_pulling_again_when_up_to_date_sends_nothing(member: Account, task: dict, clone) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    assert max_copy.pull() == 204


def test_a_new_task_shows_up_as_a_folder_on_the_next_pull(
    client: TestClient, member: Account, project: dict, task: dict, clone
) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    client.post(
        f"/projects/{project['id']}/tasks", json={"title": "Slides"}, headers=member.headers
    )
    assert max_copy.pull() == 200
    assert (max_copy.folder / "Slides" / ".keep").exists()


def test_renaming_a_task_renames_its_folder_with_everything_in_it(
    client: TestClient, member: Account, project: dict, task: dict, clone
) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"PK\x03\x04 numbers")
    max_copy.commit()
    assert max_copy.push().json()["outcome"] == "fast_forward"

    client.patch(f"/tasks/{task['id']}", json={"title": "Money"}, headers=member.headers)
    max_copy.pull()
    assert (max_copy.folder / "Money" / "plan.xlsx").read_bytes() == b"PK\x03\x04 numbers"
    assert not (max_copy.folder / "Budget").exists()


def test_a_deleted_tasks_folder_is_kept(
    client: TestClient, lead: Account, member: Account, project: dict, task: dict, clone
) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"data")
    max_copy.commit()
    max_copy.push()
    client.delete(f"/tasks/{task['id']}", headers=lead.headers)
    max_copy.pull()
    assert (max_copy.folder / "Budget" / "plan.xlsx").exists()


# ---------------------------------------------------------------------- push


def test_a_push_from_someone_up_to_date_simply_becomes_the_latest(
    db_session: Session, lead: Account, member: Account, project: dict, task: dict, clone
) -> None:
    max_copy, lena_copy = clone(member, "max"), clone(lead, "lena")
    max_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"v1")
    mine = max_copy.commit("first budget")

    response = max_copy.push()
    assert response.status_code == 200, response.text
    assert response.json() == {
        "outcome": "fast_forward",
        "head": mine,
        "conflict_id": None,
        "conflict_paths": [],
    }
    assert _main(db_session, project) == mine

    lena_copy.pull()
    assert (lena_copy.folder / "Budget" / "plan.xlsx").read_bytes() == b"v1"
    assert lena_copy.git("log", "-1", "--format=%ae") == member.email


def test_pushing_nothing_new_changes_nothing(member: Account, task: dict, clone) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"v1")
    old = max_copy.commit()
    bundle = max_copy.bundle()
    max_copy.push(bundle)
    again = max_copy.push(bundle)
    assert again.json()["outcome"] == "up_to_date"
    assert again.json()["head"] == old


def test_changes_to_different_files_are_combined(
    lead: Account, member: Account, task: dict, clone
) -> None:
    max_copy, lena_copy = clone(member, "max"), clone(lead, "lena")
    max_copy.pull()
    lena_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"max")
    max_copy.commit()
    max_copy.push()

    lena_copy.write("Budget/notes.docx", b"lena")
    lena_copy.commit()
    response = lena_copy.push()
    assert response.json()["outcome"] == "merged"

    max_copy.pull()
    assert (max_copy.folder / "Budget" / "plan.xlsx").read_bytes() == b"max"
    assert (max_copy.folder / "Budget" / "notes.docx").read_bytes() == b"lena"


def test_two_changes_to_one_file_are_parked_for_a_lead(
    db_session: Session,
    lead: Account,
    member: Account,
    project: dict,
    task: dict,
    clone,
) -> None:
    max_copy, lena_copy = clone(member, "max"), clone(lead, "lena")
    max_copy.pull()
    lena_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"max's numbers")
    max_copy.commit()
    max_copy.push()
    before = _main(db_session, project)

    lena_copy.write("Budget/plan.xlsx", b"lena's numbers")
    lena_mine = lena_copy.commit()
    response = lena_copy.push()
    body = response.json()
    assert body["outcome"] == "conflict"
    assert body["conflict_paths"] == ["Budget/plan.xlsx"]
    assert body["head"] == before
    assert _main(db_session, project) == before  # nothing overwritten

    conflict = db_session.get(FileConflict, body["conflict_id"])
    assert conflict.status == "open"
    assert conflict.incoming_commit == lena_mine
    assert conflict.submitted_by_id == lead.id
    assert json.loads(conflict.file_paths) == ["Budget/plan.xlsx"]

    # Max's copy is untouched by Lena's parked push.
    max_copy.pull()
    assert (max_copy.folder / "Budget" / "plan.xlsx").read_bytes() == b"max's numbers"


def test_pushing_again_replaces_your_earlier_parked_push(
    db_session: Session, lead: Account, member: Account, task: dict, clone
) -> None:
    max_copy, lena_copy = clone(member, "max"), clone(lead, "lena")
    max_copy.pull()
    lena_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"max")
    max_copy.commit()
    max_copy.push()
    lena_copy.write("Budget/plan.xlsx", b"lena 1")
    lena_copy.commit()
    first = lena_copy.push().json()["conflict_id"]
    lena_copy.write("Budget/plan.xlsx", b"lena 2")
    lena_copy.commit()
    second = lena_copy.push().json()["conflict_id"]

    db_session.expire_all()
    assert db_session.get(FileConflict, first).status == "replaced"
    assert db_session.get(FileConflict, second).status == "open"
    statuses = db_session.scalars(select(FileConflict.status)).all()
    assert sorted(statuses) == ["open", "replaced"]


# ------------------------------------------------------------------ refusals


def test_versions_signed_by_someone_else_are_refused(member: Account, task: dict, clone) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"v1")
    _git(max_copy.folder, "add", "-A")
    _git(max_copy.folder, "commit", "-q", "-m", "x", email="ceo@example.com")
    response = max_copy.push()
    assert response.status_code == 422
    assert "different email address" in response.json()["detail"]


@pytest.mark.skipif(os.name == "nt", reason="making a link needs extra rights on Windows")
def test_links_are_refused(member: Account, task: dict, clone) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    os.symlink("/etc/passwd", max_copy.folder / "Budget" / "secret")
    max_copy.commit()
    response = max_copy.push()
    assert response.status_code == 422
    assert "shortcut" in response.json()["detail"]


def test_changing_the_kairos_folder_is_refused(member: Account, task: dict, clone) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    max_copy.write(FOLDERS_FILE, b'{"tasks": {}}')
    max_copy.commit()
    response = max_copy.push()
    assert response.status_code == 422
    assert ".kairos" in response.json()["detail"]


def test_changing_the_kairos_folder_is_refused_when_combining_too(
    lead: Account, member: Account, task: dict, clone
) -> None:
    max_copy, lena_copy = clone(member, "max"), clone(lead, "lena")
    max_copy.pull()
    lena_copy.pull()
    max_copy.write("Budget/a.txt", b"a")
    max_copy.commit()
    max_copy.push()
    lena_copy.write(".kairos/extra.txt", b"sneaky")
    lena_copy.commit()
    assert lena_copy.push().status_code == 422


def test_something_that_isnt_a_bundle_is_refused(
    tmp_path: Path, member: Account, task: dict, clone
) -> None:
    max_copy = clone(member, "max")
    junk = tmp_path / "junk.bundle"
    junk.write_bytes(b"this is not a bundle")
    response = max_copy.push(junk)
    assert response.status_code == 422


def test_a_repository_with_its_own_unrelated_history_is_refused(
    tmp_path: Path, member: Account, task: dict, clone
) -> None:
    stranger = clone(member, "stranger")  # never pulled
    stranger.write("x.txt", b"x")
    stranger.commit()
    response = stranger.push()
    assert response.status_code == 422


def test_a_completed_project_can_be_pulled_but_not_pushed_to(
    client: TestClient, lead: Account, member: Account, project: dict, task: dict, clone
) -> None:
    max_copy = clone(member, "max")
    max_copy.pull()
    max_copy.write("Budget/plan.xlsx", b"v1")
    max_copy.commit()
    client.patch(f"/projects/{project['id']}", json={"status": "completed"}, headers=lead.headers)
    response = max_copy.push()
    assert response.status_code == 409
    assert "completed" in response.json()["detail"]
    assert clone(member, "again").pull() == 200


def test_outsiders_cant_see_or_push(
    client: TestClient, outsider: Account, project: dict, task: dict, clone
) -> None:
    for url in (f"/projects/{project['id']}/files", f"/projects/{project['id']}/files/bundle"):
        assert client.get(url, headers=outsider.headers).status_code == 404
    olga = clone(outsider, "olga")
    olga.write("x.txt", b"x")
    olga.commit()
    assert olga.push().status_code == 404


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/projects/1/files"),
        ("get", "/projects/1/files/bundle"),
        ("post", "/projects/1/files/push"),
    ],
)
def test_every_project_file_route_requires_login(client: TestClient, method: str, url: str) -> None:
    assert getattr(client, method)(url).status_code == 401


@pytest.mark.parametrize(
    "have", ["main", "--output=/tmp/x", "abc", "G" * 40, "^" + "a" * 40, "--x=" + "a" * 40]
)
def test_a_bad_have_is_refused_before_git_sees_it(
    client: TestClient, member: Account, project: dict, have: str
) -> None:
    response = client.get(
        f"/projects/{project['id']}/files/bundle", params={"have": have}, headers=member.headers
    )
    assert response.status_code == 422


def test_an_unknown_have_gets_everything(
    client: TestClient, member: Account, project: dict, task: dict
) -> None:
    response = client.get(
        f"/projects/{project['id']}/files/bundle",
        params={"have": "a" * 40},
        headers=member.headers,
    )
    assert response.status_code == 200


def test_a_push_over_the_upload_limit_is_refused(
    db_session: Session, member: Account, task: dict, clone
) -> None:
    db_session.get(ServerSettings, 1).max_upload_size_bytes = 1024
    db_session.commit()
    max_copy = clone(member, "max")
    max_copy.pull()
    max_copy.write("Budget/big.bin", os.urandom(50_000))
    max_copy.commit()
    response = max_copy.push()
    assert response.status_code == 413
    assert "limit" in response.json()["detail"]


def test_without_git_on_the_host_the_app_is_told_why(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, member: Account, project: dict
) -> None:
    monkeypatch.setattr(git_store, "find_git", lambda: None)
    body = client.get(f"/projects/{project['id']}/files", headers=member.headers).json()
    assert body == {"git_available": False, "head": None, "task_folders": {}}
    response = client.get(f"/projects/{project['id']}/files/bundle", headers=member.headers)
    assert response.status_code == 503
    assert "git-scm.com" in response.json()["detail"]


def test_two_projects_never_share_files(
    client: TestClient, lead: Account, member: Account, team: dict, tmp_path: Path
) -> None:
    ids = []
    for name in ("One", "Two"):
        project = client.post(
            f"/teams/{team['id']}/projects", json={"name": name}, headers=lead.headers
        ).json()
        client.post(f"/projects/{project['id']}/tasks", json={"title": name}, headers=lead.headers)
        ids.append(project["id"])
    first = Clone(client, member, ids[0], tmp_path / "one")
    second = Clone(client, member, ids[1], tmp_path / "two")
    first.pull()
    second.pull()
    assert (first.folder / "One").exists() and not (first.folder / "Two").exists()
    assert (second.folder / "Two").exists() and not (second.folder / "One").exists()
    # A bundle of one project's files means nothing to the other.
    first.write("One/a.txt", b"a")
    first.commit()
    bundle = first.bundle()
    second_push = second.push(bundle)
    assert second_push.status_code == 422


# ---------------------------------------------------------------- git_store


def test_main_only_moves_from_where_it_was_expected(tmp_path: Path) -> None:
    repo = tmp_path / "r.git"
    git_store.init_repo(repo)
    blob = git_store.hash_blob(repo, b"x")
    first = git_store.write_commit(
        repo, [], {"a.txt": Entry("100644", blob)}, "one", author_name="A", author_email="a@x"
    )
    git_store.update_main(repo, first, None, "test")
    second = git_store.write_commit(repo, [first], {}, "two", author_name="A", author_email="a@x")
    with pytest.raises(git_store.RefMoved):
        git_store.update_main(repo, second, "b" * 40, "test")
    assert git_store.head(repo) == first
    git_store.update_main(repo, second, first, "test")
    assert git_store.head(repo) == second
