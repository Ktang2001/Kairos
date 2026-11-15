"""Tests for the Dashboard's Team Workload panel (client/views/workload_panel.py)."""

import pytest
from pytestqt.qtbot import QtBot

from client.views.workload_panel import WorkloadBar, WorkloadPanel, workload_details


def _person(user_id: int, name: str, open_: int, overdue: int = 0, subtasks: int = 0) -> dict:
    return {
        "user": {"id": user_id, "name": name, "email": f"{name}@x", "role": "member"},
        "open": open_,
        "overdue": overdue,
        "open_subtasks": subtasks,
    }


PEOPLE = [
    _person(1, "Nick", 6, overdue=2, subtasks=3),
    _person(2, "Kaleb", 3, subtasks=1),
    _person(3, "Olga", 0),
]


@pytest.fixture
def panel(qtbot: QtBot) -> WorkloadPanel:
    widget = WorkloadPanel()
    qtbot.addWidget(widget)
    widget.resize(420, 400)
    widget.show()
    return widget


def test_one_row_per_person_busiest_first_on_one_scale(panel: WorkloadPanel) -> None:
    panel.show_data({"workload": PEOPLE}, my_id=2)
    names = [row.name_label.full_text for row in panel.rows]
    assert names == ["Nick", "Kaleb (you)", "Olga"]
    assert [row.figure_label.text() for row in panel.rows] == ["6 tasks", "3 tasks", "0 tasks"]
    assert [row.bar.fraction for row in panel.rows] == [1.0, 0.5, 0.0]
    assert panel.summary_label.text() == (
        "3 people · 1 with overdue work · 1 with nothing assigned"
    )
    assert panel.empty_label.isHidden()


def test_details_are_in_words(panel: WorkloadPanel) -> None:
    panel.show_data({"workload": PEOPLE}, my_id=None)
    details = [row.detail_label.full_text for row in panel.rows]
    assert details == ["2 overdue · 3 open subtasks", "1 open subtask", "Nothing assigned"]
    assert "6 open tasks, 2 overdue, 3 open subtasks" in panel.rows[0].toolTip()


def test_workload_details_for_open_work_with_nothing_overdue() -> None:
    assert workload_details(_person(1, "A", 2)) == "Nothing overdue"


def test_no_teammates_shows_the_empty_message(panel: WorkloadPanel) -> None:
    panel.show_data({"workload": PEOPLE}, my_id=None)
    panel.show_data({}, my_id=None)  # also: an older server without "workload"
    assert not panel.empty_label.isHidden()
    assert panel.scroll.isHidden()
    assert panel.rows == []


def test_everyone_idle_draws_no_bars(qtbot: QtBot) -> None:
    bar = WorkloadBar()
    qtbot.addWidget(bar)
    bar.resize(200, WorkloadBar.HEIGHT)
    bar.set_value(0, 0)
    assert bar.fraction == 0.0
    assert bar.bar_rect().width() == 0
    assert not bar.grab().isNull()
    bar.set_value(3, 4)
    assert bar.bar_rect().width() == pytest.approx(150)
    assert not bar.grab().isNull()
