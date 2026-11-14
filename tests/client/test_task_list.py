# ruff: noqa: F811  (the crew fixture is imported, then used as a test argument)
"""Tests for the Projects screen's task list refinements: search, status
filter, sorting, overdue / due-soon marks, the Done tick box, quick add,
"Assign to me" and the keyboard shortcuts (context.md goals #3-#6).

The live tests drive the real app window against the real API, like
tests/client/test_projects_screen.py, and check what the server holds.
"""

from datetime import datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from pytestqt.qtbot import QtBot

from client.views.projects_view import (
    DUE_COLUMN,
    STATUS_COLUMN,
    SUBTASKS_COLUMN,
    TITLE_COLUMN,
    ProjectsView,
    deadline_state,
    matches_search,
    passes_filter,
    sort_key,
)
from tests.client.test_projects_screen import (  # noqa: F401  (crew is a fixture)
    Crew,
    _open,
    _project_with_tasks,
    _settle,
    _table_titles,
    crew,
)

#: "Now" for these tests: noon on Nov 14, 2026, in this computer's zone.
NOW = datetime(2026, 11, 14, 12, 0).astimezone()
TODAY = NOW.date()


def _task(**extra) -> dict:
    task = {
        "id": 1,
        "title": "Write report",
        "description": "",
        "assignee": None,
        "start_date": None,
        "due_date": None,
        "due_at": None,
        "status": "todo",
        "subtasks_done": 0,
        "subtasks_total": 0,
    }
    task.update(extra)
    return task


# -------------------------------------------------------------- the helpers


@pytest.mark.parametrize(
    ("due", "status", "state"),
    [
        ("2026-11-01", "todo", "overdue"),
        ("2026-11-13", "in_progress", "overdue"),
        ("2026-11-01", "done", None),  # finished work is never overdue
        ("2026-11-15", "todo", "due_soon"),
        ("2026-11-21", "todo", "due_soon"),  # exactly a week away
        ("2026-11-22", "todo", None),
        (None, "todo", None),
    ],
)
def test_deadline_state(due: str | None, status: str, state: str | None) -> None:
    assert deadline_state(_task(due_date=due, status=status), NOW, TODAY) == state


def test_an_exact_deadline_earlier_today_is_overdue() -> None:
    earlier = datetime(2026, 11, 14, 9, 0).astimezone()
    task = _task(due_date="2026-11-14", due_at=earlier.isoformat())
    assert deadline_state(task, NOW, TODAY) == "overdue"


def test_search_matches_every_word_in_title_description_or_assignee() -> None:
    task = _task(
        title="Write report", description="For the client", assignee={"id": 2, "name": "Max"}
    )
    assert matches_search(task, "")
    assert matches_search(task, "REPORT")
    assert matches_search(task, "client max")
    assert not matches_search(task, "report slides")


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("all", ["late", "soon", "done", "later", "nobody"]),
        ("open", ["late", "soon", "later", "nobody"]),
        ("todo", ["late", "soon", "nobody"]),
        ("in_progress", ["later"]),
        ("done", ["done"]),
        ("overdue", ["late"]),
        ("due_soon", ["soon"]),
        ("unassigned", ["nobody"]),
    ],
)
def test_each_filter(key: str, expected: list[str]) -> None:
    someone = {"id": 2, "name": "Max"}
    tasks = [
        _task(title="late", due_date="2026-11-01", assignee=someone),
        _task(title="soon", due_date="2026-11-16", assignee=someone),
        _task(title="done", due_date="2026-11-01", status="done"),
        _task(title="later", due_date="2026-12-20", status="in_progress", assignee=someone),
        _task(title="nobody"),
    ]
    shown = [t["title"] for t in tasks if passes_filter(t, key, NOW, TODAY)]
    assert shown == expected


def test_sort_keys_put_blanks_last() -> None:
    dated = _task(due_date="2026-11-20", subtasks_done=1, subtasks_total=2)
    undated = _task()
    assert sort_key(dated, DUE_COLUMN) < sort_key(undated, DUE_COLUMN)
    assert sort_key(dated, SUBTASKS_COLUMN) < sort_key(undated, SUBTASKS_COLUMN)
    order = sorted(["done", "todo", "in_progress"], key=lambda s: sort_key(_task(status=s), 4))
    assert order == ["todo", "in_progress", "done"]


# ----------------------------------------------------------- in the app


def _deadline_project(crew: Crew) -> dict:
    return _project_with_tasks(
        crew,
        {"title": "Banner", "due_date": "2026-12-20"},
        {"title": "Audit", "due_date": "2026-11-01"},
        {"title": "Copy", "due_date": "2026-11-16", "status": "in_progress"},
        {"title": "Launch", "status": "done", "due_date": "2026-11-02"},
    )


def _open_at_now(qtbot: QtBot, crew: Crew) -> ProjectsView:
    view = _open(qtbot, crew.member)
    view.clock = lambda: NOW
    view.viewmodel.refresh()
    _settle(qtbot, view)
    return view


def _due_text(view: ProjectsView, title: str) -> str:
    row = _table_titles(view).index(title)
    return view.tasks_table.item(row, DUE_COLUMN).text()


def test_overdue_and_due_soon_are_marked_in_words(qtbot: QtBot, crew: Crew) -> None:
    _deadline_project(crew)
    view = _open_at_now(qtbot, crew)
    assert _due_text(view, "Audit").endswith("· Overdue")
    assert _due_text(view, "Copy").endswith("· Due soon")
    assert "·" not in _due_text(view, "Banner")
    assert "·" not in _due_text(view, "Launch")  # done, so not overdue
    audit = view.tasks_table.item(_table_titles(view).index("Audit"), DUE_COLUMN)
    assert audit.font().bold()


def test_search_and_filter_narrow_the_list(qtbot: QtBot, crew: Crew) -> None:
    _deadline_project(crew)
    view = _open_at_now(qtbot, crew)
    assert view.task_count_label.text() == "4 tasks"

    view.task_search_input.setText("N")  # Banner, Launch
    assert sorted(_table_titles(view)) == ["Banner", "Launch"]
    assert view.task_count_label.text() == "Showing 2 of 4 tasks"

    view.task_filter_combo.setCurrentIndex(view.task_filter_combo.findData("open"))
    assert _table_titles(view) == ["Banner"]

    view.task_search_input.clear()
    view.task_filter_combo.setCurrentIndex(view.task_filter_combo.findData("overdue"))
    assert _table_titles(view) == ["Audit"]

    view.task_search_input.setText("nothing like this")
    assert _table_titles(view) == []
    assert view.task_count_label.text() == "No tasks match (of 4)"


def test_clicking_a_heading_sorts_and_clicking_again_reverses(qtbot: QtBot, crew: Crew) -> None:
    _deadline_project(crew)
    view = _open_at_now(qtbot, crew)
    header = view.tasks_table.horizontalHeader()

    header.setSortIndicator(TITLE_COLUMN, Qt.SortOrder.AscendingOrder)
    assert _table_titles(view) == ["Audit", "Banner", "Copy", "Launch"]
    header.setSortIndicator(TITLE_COLUMN, Qt.SortOrder.DescendingOrder)
    assert _table_titles(view) == ["Launch", "Copy", "Banner", "Audit"]

    header.setSortIndicator(STATUS_COLUMN, Qt.SortOrder.AscendingOrder)
    assert _table_titles(view)[-1] == "Launch"  # done comes last
    header.setSortIndicator(DUE_COLUMN, Qt.SortOrder.AscendingOrder)
    assert _table_titles(view) == ["Audit", "Launch", "Copy", "Banner"]


def test_sorting_survives_the_automatic_refresh(qtbot: QtBot, crew: Crew) -> None:
    _deadline_project(crew)
    view = _open_at_now(qtbot, crew)
    view.tasks_table.horizontalHeader().setSortIndicator(TITLE_COLUMN, Qt.SortOrder.DescendingOrder)
    view.viewmodel.refresh()
    _settle(qtbot, view)
    assert _table_titles(view) == ["Launch", "Copy", "Banner", "Audit"]


def test_ticking_a_row_marks_the_task_done_and_unticking_reopens_it(
    qtbot: QtBot, crew: Crew
) -> None:
    project = _project_with_tasks(crew, {"title": "Draft", "status": "in_progress"})
    view = _open(qtbot, crew.member)
    item = view.tasks_table.item(0, TITLE_COLUMN)
    assert item.checkState() == Qt.CheckState.Unchecked

    item.setCheckState(Qt.CheckState.Checked)
    _settle(qtbot, view)
    assert crew.lead.client.list_tasks(project["id"])[0]["status"] == "done"
    assert view.tasks_table.item(0, TITLE_COLUMN).checkState() == Qt.CheckState.Checked

    view.tasks_table.item(0, TITLE_COLUMN).setCheckState(Qt.CheckState.Unchecked)
    _settle(qtbot, view)
    assert crew.lead.client.list_tasks(project["id"])[0]["status"] == "todo"


def test_a_completed_projects_rows_have_no_tick_box(qtbot: QtBot, crew: Crew) -> None:
    project = _project_with_tasks(crew, {"title": "Draft"})
    crew.lead.client.update_project(project["id"], status="completed")
    view = _open(qtbot, crew.member)
    item = view.tasks_table.item(0, TITLE_COLUMN)
    assert not item.flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert item.data(Qt.ItemDataRole.CheckStateRole) is None
    assert not view.quick_add_input.isEnabled()


def test_quick_add_creates_a_task_and_clears_the_box(qtbot: QtBot, crew: Crew) -> None:
    project = _project_with_tasks(crew)
    view = _open(qtbot, crew.member)
    view.quick_add_input.setText("Call the printer")
    view.quick_add_input.returnPressed.emit()
    assert view.quick_add_input.text() == ""
    _settle(qtbot, view)
    [task] = crew.lead.client.list_tasks(project["id"])
    assert task["title"] == "Call the printer"
    assert task["status"] == "todo"
    assert _table_titles(view) == ["Call the printer"]
    assert view.viewmodel.task_id == task["id"]  # it opens in the editor


def test_quick_add_refuses_a_blank_title_and_keeps_the_box(qtbot: QtBot, crew: Crew) -> None:
    project = _project_with_tasks(crew)
    view = _open(qtbot, crew.member)
    view.quick_add_input.setText("   ")
    view.quick_add_input.returnPressed.emit()
    assert view.error_label.text()
    assert crew.lead.client.list_tasks(project["id"]) == []


def test_assign_to_me_for_a_task_and_a_subtask(qtbot: QtBot, crew: Crew) -> None:
    project = _project_with_tasks(crew, {"title": "Draft"})
    task_id = crew.lead.client.list_tasks(project["id"])[0]["id"]
    crew.lead.client.create_subtask(task_id, title="Outline")
    view = _open(qtbot, crew.member)
    view.tasks_table.selectRow(0)
    _settle(qtbot, view)
    me = crew.member.user["id"]

    assert view.assign_me_button.isVisibleTo(view)
    view.assign_me_button.click()
    assert view.assignee_combo.currentData() == me
    view.save_task_button.click()
    _settle(qtbot, view)
    assert crew.lead.client.get_task(task_id)["assignee"]["id"] == me

    view.subtasks_list.setCurrentRow(0)
    view.subtask_assign_me_button.click()
    view.save_subtask_button.click()
    _settle(qtbot, view)
    [subtask] = crew.lead.client.get_task(task_id)["subtasks"]
    assert subtask["assignee"]["id"] == me


def _shortcut(view: ProjectsView, keys: QKeySequence) -> QShortcut:
    [shortcut] = [s for s in view.findChildren(QShortcut) if s.key() == keys]
    return shortcut


def test_keyboard_shortcuts(qtbot: QtBot, crew: Crew) -> None:
    project = _project_with_tasks(crew, {"title": "Draft"})
    view = _open(qtbot, crew.member)
    view.tasks_table.selectRow(0)
    _settle(qtbot, view)
    assert view.viewmodel.task_id is not None

    _shortcut(view, QKeySequence(QKeySequence.StandardKey.New)).activated.emit()
    _settle(qtbot, view)
    assert view.viewmodel.task_id is None
    assert view.save_task_button.text() == "Create task"

    _shortcut(view, QKeySequence(QKeySequence.StandardKey.Find)).activated.emit()
    assert view.task_search_input.hasFocus() or view.focusWidget() is view.task_search_input

    crew.lead.client.create_task(project["id"], title="From elsewhere")
    _shortcut(view, QKeySequence(Qt.Key.Key_F5)).activated.emit()
    _settle(qtbot, view)
    assert "From elsewhere" in _table_titles(view)
    assert view.refresh_button.toolTip() == "Refresh (F5)"
