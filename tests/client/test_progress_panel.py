"""Tests for the Dashboard's Team Progress panel (client/views/progress_panel.py):
task and project completion statistics."""

import httpx
import pytest
from PySide6.QtCore import QPointF
from pytestqt.qtbot import QtBot

from client.api_client import ApiClient
from client.views.progress_panel import (
    BLUE_ON_DARK,
    BLUE_ON_LIGHT,
    MeterBar,
    ProgressPanel,
    WeeklyChart,
    project_details,
)
from shared.roles import ROLE_PROJECT_LEAD
from tests.client.conftest import SETUP_TIMEOUT, TEST_PASSWORD, set_live_role, unique_email

WEEKS = [
    {"ends": "2026-10-10", "done": 2},
    {"ends": "2026-10-17", "done": 4},
    {"ends": "2026-10-24", "done": 0},
    {"ends": "2026-10-31", "done": 8},
    {"ends": "2026-11-07", "done": 1},
    {"ends": "2026-11-14", "done": 5},
]


def _project(**extra) -> dict:
    project = {
        "id": 1,
        "name": "Website",
        "team_id": 1,
        "team_name": "Alpha",
        "status": "active",
        "tasks": {"todo": 2, "in_progress": 1, "done": 3, "total": 6},
        "percent_complete": 50.0,
        "overdue": 1,
        "subtasks": {"todo": 1, "in_progress": 0, "done": 3, "total": 4},
        "due_soon": 2,
        "completed_recently": 1,
        "unassigned_open": 1,
    }
    project.update(extra)
    return project


def _data() -> dict:
    return {
        "overview": {
            "teams": 1,
            "active_projects": 1,
            "completed_projects": 1,
            "tasks": {"todo": 9, "in_progress": 5, "done": 20, "total": 34},
            "overdue": 3,
            "due_soon": 4,
            "unassigned_open": 2,
            "completed_recently": 5,
            "subtasks": {"todo": 6, "in_progress": 1, "done": 11, "total": 18},
            "percent_complete": 58.8,
            "completed_on_time": 14,
            "completed_late": 3,
            "completed_by_week": WEEKS,
        },
        "projects": [_project(), _project(id=2, name="Proposal", status="completed")],
    }


@pytest.fixture
def panel(qtbot: QtBot) -> ProgressPanel:
    widget = ProgressPanel()
    qtbot.addWidget(widget)
    widget.resize(700, 600)
    widget.show()
    return widget


# ------------------------------------------------------------------ headline


def test_the_headline_shows_overall_completion(panel: ProgressPanel) -> None:
    panel.show_data(_data())
    assert panel.hero_label.text() == "58.8%"
    assert panel.hero_caption.text() == "of 34 tasks done"
    assert panel.overall_meter.fraction == pytest.approx(0.588)
    assert panel.breakdown_label.text() == (
        "To do 9 · In progress 5 · Done 20\nSubtasks: 11 of 18 done"
    )
    assert panel.on_time_label.text() == ("On time: 14 of 17 finished tasks with a deadline (82%)")
    assert panel.recent_label.text() == (
        "Finished in the last 7 days: 5 · Overdue: 3 · Unassigned: 2 · "
        "Projects: 1 active, 1 completed"
    )
    assert panel.empty_label.isHidden()


def test_no_finished_deadlines_yet_is_said_plainly(panel: ProgressPanel) -> None:
    data = _data()
    data["overview"].update(completed_on_time=0, completed_late=0)
    panel.show_data(data)
    assert panel.on_time_label.text() == "On time: no finished tasks with a deadline yet"


def test_no_work_shows_the_empty_message(panel: ProgressPanel) -> None:
    panel.show_data(
        {
            "overview": {"tasks": {"todo": 0, "in_progress": 0, "done": 0, "total": 0}},
            "projects": [],
        }
    )
    assert not panel.empty_label.isHidden()
    assert panel.content.isHidden()


def test_an_older_server_without_the_new_figures_still_shows_progress(
    panel: ProgressPanel,
) -> None:
    """A server from before these statistics sends only the task counts."""
    data = {
        "overview": {
            "active_projects": 1,
            "completed_projects": 0,
            "tasks": {"todo": 1, "in_progress": 0, "done": 3, "total": 4},
            "overdue": 0,
            "unassigned_open": 0,
            "completed_recently": 1,
        },
        "projects": [
            {
                "id": 1,
                "name": "Website",
                "team_id": 1,
                "team_name": "Alpha",
                "status": "active",
                "tasks": {"todo": 1, "in_progress": 0, "done": 3, "total": 4},
                "percent_complete": 75.0,
                "overdue": 0,
            }
        ],
    }
    panel.show_data(data)
    assert panel.hero_label.text() == "75%"
    assert panel.breakdown_label.text() == "To do 1 · In progress 0 · Done 3"
    assert panel.chart.isHidden()
    assert panel.project_rows[0].detail_label.full_text == "3 of 4 tasks done"


# --------------------------------------------------------------- weekly chart


def test_the_weekly_chart_shows_every_week(panel: ProgressPanel) -> None:
    panel.show_data(_data())
    chart = panel.chart
    assert chart.weeks == WEEKS
    assert chart.describe(5) == "7 days to Nov 14: 5 tasks finished"
    assert chart.describe(4) == "7 days to Nov 07: 1 task finished"
    # Every week is in the tooltip, so the figures are readable without colour.
    for index in range(len(WEEKS)):
        assert chart.describe(index) in chart.toolTip()


def test_columns_scale_to_the_busiest_week(qtbot: QtBot) -> None:
    chart = WeeklyChart()
    qtbot.addWidget(chart)
    chart.resize(300, 120)
    chart.set_weeks(WEEKS)
    busiest = chart.bar_rect(3)  # 8 done
    assert chart.bar_rect(1).height() == pytest.approx(busiest.height() / 2)  # 4 done
    assert chart.bar_rect(2).height() == 0  # nothing that week
    assert busiest.width() <= WeeklyChart.MAX_BAR_WIDTH
    # All columns stand on the same baseline.
    assert {round(chart.bar_rect(i).bottom()) for i in range(6)} == {120 - WeeklyChart.LABEL_HEIGHT}


def test_hovering_anywhere_in_a_columns_slot_finds_it(qtbot: QtBot) -> None:
    chart = WeeklyChart()
    qtbot.addWidget(chart)
    chart.resize(300, 120)
    chart.set_weeks(WEEKS)
    assert chart.bar_at(QPointF(5, 60)) == 0
    assert chart.bar_at(QPointF(295, 10)) == 5
    assert chart.bar_at(QPointF(150, 500)) is None


def test_an_empty_or_all_zero_chart_paints(qtbot: QtBot) -> None:
    chart = WeeklyChart()
    qtbot.addWidget(chart)
    chart.resize(300, 120)
    chart.grab()
    chart.set_weeks([{"ends": "2026-11-14", "done": 0}] * 6)
    assert chart.bar_rect(0).height() == 0
    assert not chart.grab().isNull()


# ------------------------------------------------------------------- projects


def test_each_project_gets_a_meter_row(panel: ProgressPanel) -> None:
    panel.show_data(_data())
    first, second = panel.project_rows
    assert first.name_label.full_text == "Website (Alpha)"
    assert first.figure_label.text() == "50%"
    assert first.meter.fraction == pytest.approx(0.5)
    assert first.detail_label.full_text == (
        "3 of 6 tasks done · 1 in progress · 1 overdue · 2 due soon · 1 unassigned · "
        "subtasks 3/4 · 1 finished this week"
    )
    assert second.detail_label.full_text.endswith("project completed")


def test_rows_are_replaced_on_each_load(panel: ProgressPanel) -> None:
    panel.show_data(_data())
    data = _data()
    data["projects"] = [_project(name="Only one")]
    panel.show_data(data)
    assert [row.name_label.full_text for row in panel.project_rows] == ["Only one (Alpha)"]


def test_project_details_leave_out_zeros_and_handle_no_tasks() -> None:
    quiet = _project(
        tasks={"todo": 0, "in_progress": 0, "done": 0, "total": 0},
        overdue=0,
        due_soon=0,
        completed_recently=0,
        unassigned_open=0,
        subtasks={"todo": 0, "in_progress": 0, "done": 0, "total": 0},
    )
    assert project_details(quiet) == "No tasks yet"


def test_rows_are_not_squashed_when_there_are_many(panel: ProgressPanel, qtbot: QtBot) -> None:
    """Found in a screenshot: rows were squeezed together until unreadable."""
    data = _data()
    data["projects"] = [_project(id=n, name=f"Project {n}") for n in range(12)]
    panel.show_data(data)
    qtbot.wait(20)
    heights = {row.height() for row in panel.project_rows}
    assert min(heights) >= panel.project_rows[0].sizeHint().height()


# --------------------------------------------------------------- meter, theme


def test_the_meter_clamps_and_paints(qtbot: QtBot) -> None:
    meter = MeterBar()
    qtbot.addWidget(meter)
    meter.resize(200, MeterBar.HEIGHT)
    for percent, fraction in ((-5, 0.0), (0, 0.0), (37.5, 0.375), (100, 1.0), (140, 1.0)):
        meter.set_percent(percent)
        assert meter.fraction == pytest.approx(fraction)
        assert not meter.grab().isNull()


def test_the_series_blue_is_stepped_for_each_theme() -> None:
    assert BLUE_ON_LIGHT.name() == "#2a78d6"
    assert BLUE_ON_DARK.name() == "#3987e5"


# ----------------------------------------------------------- against a server


def test_the_panel_shows_real_figures_from_the_server(
    qtbot: QtBot, panel: ProgressPanel, live_server: str
) -> None:
    email = unique_email("progress")
    body = httpx.post(
        f"{live_server}/auth/signup",
        json={"name": "Pat", "email": email, "password": TEST_PASSWORD},
        timeout=SETUP_TIMEOUT,
    ).json()
    set_live_role(email, ROLE_PROJECT_LEAD)
    client = ApiClient(base_url=live_server, token=body["token"], user_id=body["id"])
    team = client.create_team(f"Progress {email}"[:90])
    project = client.create_project(team["id"], "Website")
    client.create_task(project["id"], title="Done one", status="done")
    client.create_task(project["id"], title="Still to do")
    task = client.create_task(project["id"], title="With steps", status="in_progress")
    client.create_subtask(task["id"], title="Step", status="done")

    panel.show_data(client.get_dashboard())

    assert panel.hero_label.text() == "33.3%"
    assert panel.hero_caption.text() == "of 3 tasks done"
    assert "Subtasks: 1 of 1 done" in panel.breakdown_label.text()
    assert panel.chart.weeks[-1]["done"] == 1
    [row] = panel.project_rows
    assert row.name_label.full_text.startswith("Website (Progress")
    assert row.figure_label.text() == "33.3%"
