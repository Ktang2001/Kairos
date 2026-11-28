"""Tests for someone's own copy of a project's files (client/files/local_repo.py).

Real git, real folders. The server side is the live test server, reached
through the app's own ``ApiClient`` -- the same calls the Files tab makes.
"""

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from client.api_client import ApiClient
from client.files import LocalProjectRepo, LocalRepoError, UnsavedChanges
from client.files.local_repo import FOLDERS_FILE, LOCKED_FILE, OVERWRITE, _explain
from shared.roles import ROLE_PROJECT_LEAD
from tests.client.conftest import SETUP_TIMEOUT, TEST_PASSWORD, set_live_role, unique_email

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git installed")


@dataclass
class Person:
    client: ApiClient
    user: dict


def _person(live_server: str, name: str, role: str | None = None) -> Person:
    email = unique_email(name.lower())
    body = httpx.post(
        f"{live_server}/auth/signup",
        json={"name": name, "email": email, "password": TEST_PASSWORD},
        timeout=SETUP_TIMEOUT,
    ).json()
    if role:
        set_live_role(email, role)
    client = ApiClient(base_url=live_server, token=body["token"], user_id=body["id"])
    return Person(client, client.me())


@pytest.fixture
def team_project(live_server: str):
    """Lena (lead) and Max (member) on a team with a project and a task "Budget"."""
    lena = _person(live_server, "Lena", ROLE_PROJECT_LEAD)
    max_ = _person(live_server, "Max")
    team = lena.client.create_team(f"Files {unique_email('t')}"[:90])
    lena.client.add_member(team["id"], max_.user["email"])
    project = lena.client.create_project(team["id"], "Website")
    task = lena.client.create_task(project["id"], title="Budget")
    return lena, max_, project, task


def _copy(person: Person, project: dict, folder: Path) -> LocalProjectRepo:
    """Get the project's files into ``folder``, as "Get project files" does."""
    info = person.client.get_project_files(project["id"])
    repo = LocalProjectRepo(folder)
    repo.create(info["files_id"], person.user["name"], person.user["email"])
    _pull(person, project, repo)
    return repo


def _pull(person: Person, project: dict, repo: LocalProjectRepo):
    bundle = repo.folder.parent / f"{repo.folder.name}.bundle"
    if person.client.download_project_bundle(project["id"], repo.origin(), bundle):
        repo.take_bundle(bundle)
    return repo.merge_origin()


def _push(person: Person, project: dict, repo: LocalProjectRepo) -> dict:
    bundle = repo.folder.parent / f"{repo.folder.name}-push.bundle"
    assert repo.bundle_for_push(bundle)
    result = person.client.push_project_bundle(project["id"], bundle)
    if result["outcome"] == "fast_forward":
        repo.record_pushed(result["head"])
    return result


def test_a_copy_has_a_folder_for_each_task(team_project, tmp_path: Path) -> None:
    _lena, max_, project, task = team_project
    repo = _copy(max_, project, tmp_path / "Website")
    assert repo.task_folder(task["id"]) == tmp_path / "Website" / "Budget"
    assert json.loads((repo.folder / FOLDERS_FILE).read_text())["tasks"] == {
        str(task["id"]): "Budget"
    }
    assert repo.status() == []
    assert repo.files_id() == max_.client.get_project_files(project["id"])["files_id"]


def test_saving_a_version_and_pushing_it(team_project, tmp_path: Path) -> None:
    lena, max_, project, _task = team_project
    mine = _copy(max_, project, tmp_path / "max")
    (mine.folder / "Budget" / "plan.xlsx").write_bytes(b"PK numbers")
    assert [(c.status, c.path) for c in mine.status()] == [("new", "Budget/plan.xlsx")]
    assert mine.ahead_behind() == (0, 0)
    mine.save_version("First budget")
    assert mine.ahead_behind() == (1, 0)
    assert _push(max_, project, mine)["outcome"] == "fast_forward"
    assert mine.ahead_behind() == (0, 0)

    theirs = _copy(lena, project, tmp_path / "lena")
    assert (theirs.folder / "Budget" / "plan.xlsx").read_bytes() == b"PK numbers"
    [latest, *_] = theirs.history()
    assert (latest.message, latest.author) == ("First budget", "Max")
    assert latest.files == (("added", "Budget/plan.xlsx"),)


def test_nothing_to_push_is_said_so(team_project, tmp_path: Path) -> None:
    _lena, max_, project, _task = team_project
    repo = _copy(max_, project, tmp_path / "max")
    assert repo.bundle_for_push(tmp_path / "x.bundle") is False


def test_pulling_combines_versions_of_different_files(team_project, tmp_path: Path) -> None:
    lena, max_, project, _task = team_project
    mine, theirs = _copy(max_, project, tmp_path / "max"), _copy(lena, project, tmp_path / "lena")
    (theirs.folder / "Budget" / "a.docx").write_bytes(b"lena")
    theirs.save_version("Lena's")
    _push(lena, project, theirs)
    (mine.folder / "Budget" / "b.docx").write_bytes(b"max")
    mine.save_version("Max's")
    assert _pull(max_, project, mine).outcome == "merged"
    assert {p.name for p in (mine.folder / "Budget").iterdir()} >= {"a.docx", "b.docx"}
    assert _push(max_, project, mine)["outcome"] == "fast_forward"


def test_pulling_when_both_changed_one_file_changes_nothing_here(
    team_project, tmp_path: Path
) -> None:
    lena, max_, project, _task = team_project
    mine, theirs = _copy(max_, project, tmp_path / "max"), _copy(lena, project, tmp_path / "lena")
    for repo, who in ((theirs, lena), (mine, max_)):
        (repo.folder / "Budget" / "plan.xlsx").write_bytes(who.user["name"].encode())
        repo.save_version(who.user["name"])
    _push(lena, project, theirs)
    head_before = mine.head()

    outcome = _pull(max_, project, mine)
    assert (outcome.outcome, outcome.files) == ("conflict", ("Budget/plan.xlsx",))
    # Backed out completely: Max's own version, nothing half-merged.
    assert mine.head() == head_before
    assert (mine.folder / "Budget" / "plan.xlsx").read_bytes() == b"Max"
    assert mine.status() == []
    assert not (mine.folder / ".git" / "MERGE_HEAD").exists()
    # Pushing parks it for a lead.
    assert _push(max_, project, mine)["outcome"] == "conflict"


def test_pulling_with_unsaved_changes_is_refused(team_project, tmp_path: Path) -> None:
    lena, max_, project, _task = team_project
    mine, theirs = _copy(max_, project, tmp_path / "max"), _copy(lena, project, tmp_path / "lena")
    (theirs.folder / "Budget" / "a.docx").write_bytes(b"lena")
    theirs.save_version("Lena's")
    _push(lena, project, theirs)
    (mine.folder / "Budget" / "draft.docx").write_bytes(b"unsaved")
    with pytest.raises(UnsavedChanges):
        _pull(max_, project, mine)
    assert (mine.folder / "Budget" / "draft.docx").read_bytes() == b"unsaved"


def test_restoring_brings_old_files_back_as_a_new_version(team_project, tmp_path: Path) -> None:
    _lena, max_, project, task = team_project
    repo = _copy(max_, project, tmp_path / "max")
    plan = repo.folder / "Budget" / "plan.xlsx"
    plan.write_bytes(b"v1")
    repo.save_version("one")
    plan.write_bytes(b"v2")
    (repo.folder / "Budget" / "extra.txt").write_bytes(b"x")
    repo.save_version("two")
    first = next(v for v in repo.history() if v.message == "one")

    assert repo.restore(first.oid, "Budget/plan.xlsx", "Back to one") is not None
    assert plan.read_bytes() == b"v1"
    assert (repo.folder / "Budget" / "extra.txt").exists()
    assert [v.message for v in repo.history()][:3] == ["Back to one", "two", "one"]

    repo.restore(first.oid, None, "Everything back to one")
    assert not (repo.folder / "Budget" / "extra.txt").exists()
    # Kairos's own folder is never rolled back.
    assert repo.task_folder(task["id"]) is not None


def test_restoring_with_unsaved_changes_is_refused(team_project, tmp_path: Path) -> None:
    _lena, max_, project, _task = team_project
    repo = _copy(max_, project, tmp_path / "max")
    first = repo.history()[-1]
    (repo.folder / "Budget" / "new.txt").write_bytes(b"x")
    with pytest.raises(UnsavedChanges):
        repo.restore(first.oid, None, "x")


def test_an_old_version_can_be_opened_without_changing_anything(
    team_project, tmp_path: Path
) -> None:
    _lena, max_, project, _task = team_project
    repo = _copy(max_, project, tmp_path / "max")
    plan = repo.folder / "Budget" / "plan.xlsx"
    plan.write_bytes(b"old")
    repo.save_version("one")
    plan.write_bytes(b"new")
    repo.save_version("two")
    old = next(v for v in repo.history() if v.message == "one")
    out = repo.export_version(old.oid, "Budget/plan.xlsx", tmp_path / "out" / "plan.xlsx")
    assert out.read_bytes() == b"old"
    assert plan.read_bytes() == b"new" and repo.status() == []


def test_a_new_copy_never_mixes_with_files_already_in_its_folder(tmp_path: Path) -> None:
    folder = tmp_path / "taken"
    folder.mkdir()
    (folder / "mine.txt").write_text("keep me")
    with pytest.raises(LocalRepoError, match="isn't empty"):
        LocalProjectRepo(folder).create("f" * 32, "Max", "max@example.com")
    assert (folder / "mine.txt").read_text() == "keep me"


def test_file_names_with_odd_characters_work(tmp_path: Path) -> None:
    repo = LocalProjectRepo(tmp_path / "p")
    repo.create("f" * 32, "Max", "max@example.com")
    # [ ] are wildcards to git unless taken literally; ü and ï need UTF-8 names.
    name = "Q3 [draft] final ünï.docx"
    (repo.folder / name).write_bytes(b"x")
    repo.save_version("odd names")
    [version] = repo.history()
    assert version.files == (("added", name),)
    assert repo.restore(version.oid, name, "same") is None


def test_git_settings_of_the_person_dont_leak_in(tmp_path: Path, monkeypatch) -> None:
    """A personal hooks folder or alias must not change how Kairos's copies behave."""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 1\n")
    (hooks / "pre-commit").chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(f"[core]\n\thooksPath = {hooks}\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    repo = LocalProjectRepo(tmp_path / "p")
    repo.create("f" * 32, "Max", "max@example.com")
    (repo.folder / "a.txt").write_text("a")
    assert repo.save_version("works anyway") is not None


@pytest.mark.parametrize(
    ("stderr", "message"),
    [
        ("error: unable to unlink old 'Budget/plan.xlsx': Permission denied", LOCKED_FILE),
        ("fatal: Unable to create file 'x.docx': Device or resource busy", LOCKED_FILE),
        (
            "error: The following untracked working tree files would be overwritten by merge",
            OVERWRITE,
        ),
    ],
)
def test_gits_complaints_become_advice(stderr: str, message: str) -> None:
    assert _explain(stderr) == message


def test_a_person_without_git_is_told_how_to_get_it(monkeypatch, tmp_path: Path) -> None:
    from client.files import GitMissing, local_repo

    monkeypatch.setattr(local_repo, "find_git", lambda: None)
    with pytest.raises(GitMissing):
        LocalProjectRepo(tmp_path).head()


def test_a_copy_is_a_normal_git_repository(team_project, tmp_path: Path) -> None:
    """Anyone can open it with any git tool to recover files by hand."""
    _lena, max_, project, _task = team_project
    repo = _copy(max_, project, tmp_path / "max")
    out = subprocess.run(
        ["git", "-C", str(repo.folder), "log", "--oneline"], capture_output=True, check=True
    )
    assert out.stdout.strip()
