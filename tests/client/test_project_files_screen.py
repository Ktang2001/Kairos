"""Tests for the Files tab of the Projects screen (2026-11-28), driven like a
user would, in the real signed-in app window, against the live test server.

Each person gets their own throwaway settings file and project-files folder,
like two different computers.
"""

import shutil
import tempfile
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from pytestqt.qtbot import QtBot

from client.views.app_shell import AppShell
from client.views.projects_view import ProjectsView
from shared.roles import ROLE_ADMIN
from tests.client.test_projects_screen import (
    PROJECTS_ROW,
    WAIT_MS,
    Crew,
    Person,
    _settle,
    _theme_manager,
    crew,  # noqa: F401 - the fixture
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git installed")


def _open(qtbot: QtBot, person: Person, root: Path | None) -> ProjectsView:
    """``person``'s app on the Projects page, Files tab open; ``root`` is where
    their project folders go (None: not chosen yet)."""
    settings = QSettings(str(Path(tempfile.mkdtemp()) / "files.ini"), QSettings.Format.IniFormat)
    role = person.user["role"]
    shell = AppShell(
        person.client,
        display_name=person.user["name"],
        server_label="Test Server",
        on_switch_account=lambda: None,
        is_admin=role == ROLE_ADMIN,
        theme_manager=_theme_manager(),
        role=role,
        server_id="test-server",
        settings=settings,
    )
    qtbot.addWidget(shell)
    shell.resize(1200, 800)
    shell.show()
    shell.nav_list.setCurrentRow(PROJECTS_ROW)
    view = shell.projects_page
    view.shell = shell  # type: ignore[attr-defined]
    view.confirm = lambda _t, _q: True
    panel = view.files_panel
    panel.confirm = lambda _t, _q: True
    panel.opened = []  # type: ignore[attr-defined]
    panel.open_path = panel.opened.append  # type: ignore[attr-defined]
    if root is not None:
        settings.setValue("files/test_server/root", str(root))
    _settle(qtbot, view)
    view.tabs.setCurrentWidget(panel)
    _settle_files(qtbot, view)
    return view


def _settle_files(qtbot: QtBot, view: ProjectsView) -> None:
    vm = view.files_viewmodel
    qtbot.waitUntil(lambda: vm.loaded and not vm.busy, timeout=WAIT_MS * 2)


def _set_up(qtbot: QtBot, view: ProjectsView) -> Path:
    view.files_panel.set_up_button.click()
    _settle_files(qtbot, view)
    folder = view.files_viewmodel.state.folder
    assert folder is not None, view.files_panel.error_label.text()
    return folder


@pytest.fixture
def project(crew: Crew) -> dict:  # noqa: F811
    project = crew.lead.client.create_project(crew.team["id"], "Website")
    crew.lead.client.create_task(project["id"], title="Budget")
    return project


def test_the_tab_first_asks_where_to_keep_project_files(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path  # noqa: F811
) -> None:
    view = _open(qtbot, crew.member, root=None)
    panel = view.files_panel
    assert "Choose a folder" in panel.message_label.text()
    assert not panel.choose_root_button.isHidden()
    assert panel.set_up_button.isHidden()

    panel.choose_folder = lambda: str(tmp_path / "Kairos")
    panel.choose_root_button.click()
    _settle_files(qtbot, view)
    assert "aren't on this computer yet" in panel.message_label.text()
    assert not panel.set_up_button.isHidden()

    folder = _set_up(qtbot, view)
    assert folder == tmp_path / "Kairos" / "Website"
    assert (folder / "Budget" / ".keep").exists()
    assert panel.setup_panel.isHidden() and not panel.ready_panel.isHidden()
    assert "Up to date" in panel.status_label.text()


def test_save_push_and_pull_between_two_people(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path  # noqa: F811
) -> None:
    max_view = _open(qtbot, crew.member, tmp_path / "max")
    lena_view = _open(qtbot, crew.lead, tmp_path / "lena")
    max_folder, lena_folder = _set_up(qtbot, max_view), _set_up(qtbot, lena_view)

    (max_folder / "Budget" / "plan.xlsx").write_bytes(b"PK max's plan")
    max_view.files_panel.refresh_button.click()
    _settle_files(qtbot, max_view)
    panel = max_view.files_panel
    assert panel.changes_list.item(0).text() == "New: Budget/plan.xlsx"
    assert "1 changed file not saved" in panel.status_label.text()

    panel.message_input.setText("First budget")
    panel.save_button.click()
    _settle_files(qtbot, max_view)
    assert panel.changes_list.count() == 0
    assert "1 saved version not pushed" in panel.status_label.text()
    assert panel.history_list.item(0).text().endswith("Max  -  First budget")

    panel.push_button.click()
    _settle_files(qtbot, max_view)
    assert "Pushed" in panel.notice_label.text()
    assert "Up to date" in panel.status_label.text()

    lena_view.files_panel.refresh_button.click()
    _settle_files(qtbot, lena_view)
    assert "newer versions" in lena_view.files_panel.status_label.text()
    lena_view.files_panel.pull_button.click()
    _settle_files(qtbot, lena_view)
    assert (lena_folder / "Budget" / "plan.xlsx").read_bytes() == b"PK max's plan"
    assert "Pulled" in lena_view.files_panel.notice_label.text()


def test_unsaved_changes_are_saved_first_when_pushing(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path  # noqa: F811
) -> None:
    view = _open(qtbot, crew.member, tmp_path)
    folder = _set_up(qtbot, view)
    (folder / "Budget" / "notes.docx").write_bytes(b"notes")
    view.files_panel.refresh_button.click()
    _settle_files(qtbot, view)
    asked = []
    view.files_panel.confirm = lambda title, _q: asked.append(title) or True
    view.files_panel.push_button.click()
    _settle_files(qtbot, view)
    assert asked == ["Save your changes first?"]
    assert view.files_viewmodel.state.changes == ()
    assert view.files_viewmodel.state.history[0].message == "Saved before pushing"
    assert "Pushed" in view.files_panel.notice_label.text()


def test_declining_to_save_first_does_nothing(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path  # noqa: F811
) -> None:
    view = _open(qtbot, crew.member, tmp_path)
    folder = _set_up(qtbot, view)
    (folder / "Budget" / "notes.docx").write_bytes(b"notes")
    view.files_panel.refresh_button.click()
    _settle_files(qtbot, view)
    view.files_panel.confirm = lambda _t, _q: False
    view.files_panel.pull_button.click()
    assert not view.files_viewmodel.busy
    assert len(view.files_viewmodel.state.changes) == 1


def test_a_conflicting_push_is_said_to_wait_for_a_lead(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path  # noqa: F811
) -> None:
    max_view = _open(qtbot, crew.member, tmp_path / "max")
    lena_view = _open(qtbot, crew.lead, tmp_path / "lena")
    max_folder, lena_folder = _set_up(qtbot, max_view), _set_up(qtbot, lena_view)
    for view, folder, text in ((lena_view, lena_folder, b"lena"), (max_view, max_folder, b"max")):
        (folder / "Budget" / "plan.xlsx").write_bytes(text)
        view.files_panel.message_input.setText("my plan")
        view.files_panel.push_button.click()
        _settle_files(qtbot, view)

    notice = max_view.files_panel.notice_label.text()
    assert "Someone else changed Budget/plan.xlsx" in notice
    assert "Nothing was overwritten" in notice
    assert "waiting for a lead" in max_view.files_panel.status_label.text()
    # Pulling meanwhile changes nothing and says why.
    max_view.files_panel.pull_button.click()
    _settle_files(qtbot, max_view)
    assert "both changed Budget/plan.xlsx" in max_view.files_panel.notice_label.text()
    assert (max_folder / "Budget" / "plan.xlsx").read_bytes() == b"max"


def test_opening_and_restoring_an_earlier_version(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path  # noqa: F811
) -> None:
    view = _open(qtbot, crew.member, tmp_path)
    folder = _set_up(qtbot, view)
    panel, vm = view.files_panel, view.files_viewmodel
    plan = folder / "Budget" / "plan.xlsx"
    for text, message in ((b"v1", "one"), (b"v2", "two")):
        plan.write_bytes(text)
        panel.refresh_button.click()  # the tab notices the edited file
        _settle_files(qtbot, view)
        panel.message_input.setText(message)
        panel.save_button.click()
        _settle_files(qtbot, view)

    rows = [panel.history_list.item(i).text() for i in range(panel.history_list.count())]
    one = next(i for i, text in enumerate(rows) if text.endswith("one"))
    panel.history_list.setCurrentRow(one)
    panel.version_files_list.setCurrentRow(0)
    assert panel.version_files_list.currentItem().text() == "Added: Budget/plan.xlsx"

    panel.open_version_button.click()
    qtbot.waitUntil(lambda: bool(panel.opened), timeout=WAIT_MS)
    assert Path(panel.opened[0]).read_bytes() == b"v1"
    assert plan.read_bytes() == b"v2"

    panel.restore_file_button.click()
    _settle_files(qtbot, view)
    assert plan.read_bytes() == b"v1"
    assert vm.state.history[0].message.startswith("Restored Budget/plan.xlsx")
    assert [v.message for v in vm.state.history][1:3] == ["two", "one"]


def test_a_completed_project_can_be_pulled_but_its_files_not_changed(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path  # noqa: F811
) -> None:
    view = _open(qtbot, crew.member, tmp_path)
    _set_up(qtbot, view)
    crew.lead.client.update_project(project["id"], status="completed")
    view.viewmodel.refresh()
    _settle(qtbot, view)
    _settle_files(qtbot, view)
    panel = view.files_panel
    assert not panel.push_button.isEnabled()
    assert panel.pull_button.isEnabled()
    assert "completed" in panel.status_label.text()


def test_open_task_folder_opens_it(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path  # noqa: F811
) -> None:
    view = _open(qtbot, crew.member, tmp_path)
    view.tabs.setCurrentIndex(0)
    view.tasks_table.selectRow(0)
    _settle(qtbot, view)
    view.open_task_folder_button.click()
    assert "Files tab" in view.error_label.text()

    folder = _set_up(qtbot, view)
    view.open_task_folder_button.click()
    assert view.files_panel.opened == [folder / "Budget"]


def test_without_git_on_this_computer_the_tab_says_how_to_get_it(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    from client.viewmodels import project_files_viewmodel

    monkeypatch.setattr(project_files_viewmodel, "find_git", lambda: None)
    view = _open(qtbot, crew.member, tmp_path)
    assert "git-scm.com" in view.files_panel.message_label.text()
    assert view.files_panel.ready_panel.isHidden()


def test_a_failed_first_download_is_finished_by_pulling_into_the_same_folder(
    qtbot: QtBot, crew: Crew, project: dict, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """Found in review: a failed "Get project files" used to leave its folder
    behind, forgotten, and the next try made "Website (2)"."""
    from client.api_client import ApiClient, ApiError

    real = ApiClient.download_project_bundle
    failures = iter([True])

    def flaky(self, *args, **kwargs):
        if next(failures, False):
            raise ApiError("The server took too long to answer.")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ApiClient, "download_project_bundle", flaky)
    view = _open(qtbot, crew.member, tmp_path)
    view.files_panel.set_up_button.click()
    _settle_files(qtbot, view)
    assert "took too long" in view.files_panel.error_label.text()
    assert view.files_viewmodel.state.folder == tmp_path / "Website"

    view.files_panel.pull_button.click()
    _settle_files(qtbot, view)
    assert (tmp_path / "Website" / "Budget" / ".keep").exists()
    assert not (tmp_path / "Website (2)").exists()
