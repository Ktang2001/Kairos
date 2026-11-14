"""Tests for GET /dashboard (context.md goal #7).

Uses the shared fixtures from conftest.py: Lena (``lead``) leads team Alpha,
Max (``member``) is on it, Ada (``admin``) and Olga (``outsider``) are not.

Due dates are written relative to ``local_today()``, the same clock the route
uses, so the boundary tests (yesterday / today / +7 / +8 days) hold whatever
day the suite runs on.
"""

from collections.abc import Callable
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from server.models.task import Task
from server.services.dashboard_service import (
    DUE_SOON_DAYS,
    RECENT_DAYS,
    TREND_WEEKS,
    UPCOMING_LIMIT,
    local_today,
)
from server.services.task_service import utcnow
from tests.server.conftest import Account

TODAY = local_today()


def _days(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


@pytest.fixture
def project(client: TestClient, lead: Account, team: dict) -> dict:
    response = client.post(
        f"/teams/{team['id']}/projects", json={"name": "Website"}, headers=lead.headers
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def add_task(client: TestClient, member: Account) -> Callable[..., dict]:
    def _add(project_id: int, title: str = "t", **fields) -> dict:
        response = client.post(
            f"/projects/{project_id}/tasks",
            json={"title": title, **fields},
            headers=member.headers,
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _add


def _dashboard(client: TestClient, account: Account) -> dict:
    response = client.get("/dashboard", headers=account.headers)
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------- empty


def test_a_user_with_no_teams_gets_an_all_zero_dashboard(
    client: TestClient, outsider: Account
) -> None:
    body = _dashboard(client, outsider)
    assert body["today"] == TODAY.isoformat()
    assert body["due_soon_days"] == DUE_SOON_DAYS
    assert body["recent_days"] == RECENT_DAYS
    weeks = body["overview"].pop("completed_by_week")
    assert [week["done"] for week in weeks] == [0] * 6  # oldest first, ending now
    assert body["overview"] == {
        "teams": 0,
        "active_projects": 0,
        "completed_projects": 0,
        "tasks": {"todo": 0, "in_progress": 0, "done": 0, "total": 0},
        "overdue": 0,
        "due_soon": 0,
        "unassigned_open": 0,
        "completed_recently": 0,
        "upcoming_meetings": 0,
        "subtasks": {"todo": 0, "in_progress": 0, "done": 0, "total": 0},
        "percent_complete": 0.0,
        "completed_on_time": 0,
        "completed_late": 0,
    }
    assert body["meetings"] == []
    assert body["my_work"] == {
        "open": 0,
        "in_progress": 0,
        "overdue": 0,
        "due_soon": 0,
        "upcoming": [],
        "subtasks_open": 0,
        "subtasks_overdue": 0,
        "subtasks_due_soon": 0,
        "upcoming_subtasks": [],
    }
    assert body["projects"] == []
    assert body["workload"] == []


def test_a_project_with_no_tasks_is_zero_percent_not_an_error(
    client: TestClient, lead: Account, project: dict
) -> None:
    [stats] = _dashboard(client, lead)["projects"]
    assert stats["percent_complete"] == 0.0
    assert stats["tasks"]["total"] == 0


def test_the_dashboard_requires_login(client: TestClient) -> None:
    assert client.get("/dashboard").status_code == 401


# ------------------------------------------------------------------- overview


def test_overview_counts_teams_projects_and_task_statuses(
    client: TestClient, lead: Account, team: dict, project: dict, add_task: Callable
) -> None:
    done_project = client.post(
        f"/teams/{team['id']}/projects", json={"name": "Old"}, headers=lead.headers
    ).json()
    client.patch(
        f"/projects/{done_project['id']}", json={"status": "completed"}, headers=lead.headers
    )

    for status in ("todo", "todo", "in_progress", "done"):
        add_task(project["id"], status=status)

    overview = _dashboard(client, lead)["overview"]
    assert overview["teams"] == 1
    assert (overview["active_projects"], overview["completed_projects"]) == (1, 1)
    assert overview["tasks"] == {"todo": 2, "in_progress": 1, "done": 1, "total": 4}


@pytest.mark.parametrize(
    ("due_in_days", "overdue", "due_soon"),
    [
        (-30, True, False),
        (-1, True, False),
        (0, False, True),  # due today is not overdue yet
        (DUE_SOON_DAYS, False, True),  # the last day of the window counts
        (DUE_SOON_DAYS + 1, False, False),
        (365, False, False),
    ],
    ids=["month-ago", "yesterday", "today", "last-day-of-window", "day-after-window", "next-year"],
)
def test_overdue_and_due_soon_boundaries(
    client: TestClient,
    lead: Account,
    project: dict,
    add_task: Callable,
    due_in_days: int,
    overdue: bool,
    due_soon: bool,
) -> None:
    add_task(project["id"], due_date=_days(due_in_days))
    overview = _dashboard(client, lead)["overview"]
    assert (overview["overdue"], overview["due_soon"]) == (int(overdue), int(due_soon))


def test_done_and_undated_tasks_are_never_overdue_or_due_soon(
    client: TestClient, lead: Account, project: dict, add_task: Callable
) -> None:
    add_task(project["id"], due_date=_days(-5), status="done")
    add_task(project["id"], due_date=_days(2), status="done")
    add_task(project["id"])  # no due date
    overview = _dashboard(client, lead)["overview"]
    assert (overview["overdue"], overview["due_soon"]) == (0, 0)


def test_unassigned_open_ignores_assigned_and_done_tasks(
    client: TestClient, lead: Account, member: Account, project: dict, add_task: Callable
) -> None:
    add_task(project["id"])  # counts
    add_task(project["id"], status="in_progress")  # counts
    add_task(project["id"], assignee_id=member.id)
    add_task(project["id"], status="done")
    assert _dashboard(client, lead)["overview"]["unassigned_open"] == 2


def test_completed_recently_uses_the_completion_time(
    client: TestClient,
    lead: Account,
    project: dict,
    add_task: Callable,
    session_factory: sessionmaker[Session],
) -> None:
    recent = add_task(project["id"], status="done")
    old = add_task(project["id"], status="done")
    reopened = add_task(project["id"], status="done")
    client.patch(f"/tasks/{reopened['id']}", json={"status": "todo"}, headers=lead.headers)

    db = session_factory()
    try:
        db.execute(
            update(Task)
            .where(Task.id == old["id"])
            .values(completed_at=utcnow() - timedelta(days=RECENT_DAYS + 1))
        )
        db.commit()
    finally:
        db.close()

    assert recent  # completed just now
    assert _dashboard(client, lead)["overview"]["completed_recently"] == 1


# -------------------------------------------------------------------- my work


def test_my_work_counts_only_my_open_tasks(
    client: TestClient, lead: Account, member: Account, project: dict, add_task: Callable
) -> None:
    add_task(project["id"], assignee_id=member.id)
    add_task(project["id"], assignee_id=member.id, status="in_progress", due_date=_days(-1))
    add_task(project["id"], assignee_id=member.id, due_date=_days(3))
    add_task(project["id"], assignee_id=member.id, status="done")
    add_task(project["id"], assignee_id=lead.id)

    mine = _dashboard(client, member)["my_work"]
    assert mine["open"] == 3
    assert mine["in_progress"] == 1
    assert mine["overdue"] == 1
    assert mine["due_soon"] == 1


def test_upcoming_lists_my_next_deadlines_soonest_first_and_is_capped(
    client: TestClient, member: Account, project: dict, add_task: Callable
) -> None:
    for offset in (9, -2, 4, 1, 30, 2, 15):
        add_task(project["id"], f"due{offset:+d}", assignee_id=member.id, due_date=_days(offset))
    add_task(project["id"], "undated", assignee_id=member.id)
    add_task(project["id"], "finished", assignee_id=member.id, due_date=_days(0), status="done")

    upcoming = _dashboard(client, member)["my_work"]["upcoming"]
    assert len(upcoming) == UPCOMING_LIMIT
    assert [t["title"] for t in upcoming] == ["due-2", "due+1", "due+2", "due+4", "due+9"]
    assert upcoming[0]["project_name"] == "Website"
    assert upcoming[0]["project_id"] == project["id"]


# ------------------------------------------------------------------- projects


def test_project_stats_report_progress_and_overdue(
    client: TestClient, lead: Account, team: dict, project: dict, add_task: Callable
) -> None:
    add_task(project["id"], status="done")
    add_task(project["id"], status="done")
    add_task(project["id"], due_date=_days(-1))

    [stats] = _dashboard(client, lead)["projects"]
    assert stats["name"] == "Website"
    assert stats["team_id"] == team["id"]
    assert stats["team_name"] == "Alpha"
    assert stats["status"] == "active"
    assert stats["percent_complete"] == 66.7
    assert stats["overdue"] == 1


def test_a_fully_done_project_is_one_hundred_percent(
    client: TestClient, lead: Account, project: dict, add_task: Callable
) -> None:
    add_task(project["id"], status="done")
    assert _dashboard(client, lead)["projects"][0]["percent_complete"] == 100.0


def test_projects_are_listed_active_first(
    client: TestClient, lead: Account, team: dict, project: dict
) -> None:
    old = client.post(
        f"/teams/{team['id']}/projects", json={"name": "Archive"}, headers=lead.headers
    ).json()
    client.patch(f"/projects/{old['id']}", json={"status": "completed"}, headers=lead.headers)
    client.post(f"/teams/{team['id']}/projects", json={"name": "Blog"}, headers=lead.headers)

    names = [p["name"] for p in _dashboard(client, lead)["projects"]]
    assert names == ["Blog", "Website", "Archive"]


# ------------------------------------------------------------------- workload


def test_workload_lists_every_member_busiest_first_including_idle_people(
    client: TestClient, lead: Account, member: Account, project: dict, add_task: Callable
) -> None:
    add_task(project["id"], assignee_id=member.id)
    add_task(project["id"], assignee_id=member.id, due_date=_days(-3))
    add_task(project["id"], assignee_id=member.id, status="done")

    workload = _dashboard(client, lead)["workload"]
    assert [(w["user"]["id"], w["open"], w["overdue"]) for w in workload] == [
        (member.id, 2, 1),
        (lead.id, 0, 0),
    ]
    assert "password" not in str(workload)


# ----------------------------------------------------------------- visibility


def test_the_dashboard_only_shows_teams_the_viewer_is_on(
    client: TestClient,
    member: Account,
    make_account: Callable[..., Account],
    project: dict,
    add_task: Callable,
) -> None:
    add_task(project["id"])

    beta_lead = make_account("Bea", "project_lead")
    beta = client.post("/teams", json={"name": "Beta"}, headers=beta_lead.headers).json()
    beta_project = client.post(
        f"/teams/{beta['id']}/projects", json={"name": "Secret"}, headers=beta_lead.headers
    ).json()
    client.post(
        f"/projects/{beta_project['id']}/tasks",
        json={"title": "hidden", "due_date": _days(-1)},
        headers=beta_lead.headers,
    )

    body = _dashboard(client, member)
    assert body["overview"]["teams"] == 1
    assert body["overview"]["tasks"]["total"] == 1
    assert body["overview"]["overdue"] == 0
    assert [p["name"] for p in body["projects"]] == ["Website"]
    assert beta_lead.id not in [w["user"]["id"] for w in body["workload"]]
    assert "Secret" not in str(body) and "hidden" not in str(body)


def test_an_admin_sees_every_team(
    client: TestClient,
    admin: Account,
    make_account: Callable[..., Account],
    project: dict,
    add_task: Callable,
) -> None:
    add_task(project["id"])
    beta_lead = make_account("Bea", "project_lead")
    beta = client.post("/teams", json={"name": "Beta"}, headers=beta_lead.headers).json()
    client.post(f"/teams/{beta['id']}/projects", json={"name": "Secret"}, headers=beta_lead.headers)

    body = _dashboard(client, admin)
    assert body["overview"]["teams"] == 2
    assert sorted(p["name"] for p in body["projects"]) == ["Secret", "Website"]
    # The admin is on neither team, so has no work of their own.
    assert body["my_work"]["open"] == 0


def test_a_person_on_two_teams_appears_once_in_workload(
    client: TestClient,
    admin: Account,
    member: Account,
    make_account: Callable[..., Account],
    team: dict,
) -> None:
    beta_lead = make_account("Bea", "project_lead")
    beta = client.post("/teams", json={"name": "Beta"}, headers=beta_lead.headers).json()
    client.post(
        f"/teams/{beta['id']}/members", json={"email": member.email}, headers=beta_lead.headers
    )

    ids = [w["user"]["id"] for w in _dashboard(client, admin)["workload"]]
    assert ids.count(member.id) == 1


def test_leaving_a_team_removes_its_work_from_your_dashboard(
    client: TestClient, member: Account, team: dict, project: dict, add_task: Callable
) -> None:
    add_task(project["id"], assignee_id=member.id, due_date=_days(-1))
    client.delete(f"/teams/{team['id']}/members/{member.id}", headers=member.headers)

    body = _dashboard(client, member)
    assert body["overview"]["teams"] == 0
    assert body["my_work"]["open"] == 0


# ------------------------------------------------------- assigned subtasks


def _add_subtask(client: TestClient, account: Account, task_id: int, **fields) -> None:
    response = client.post(
        f"/tasks/{task_id}/subtasks", json={"title": "Step", **fields}, headers=account.headers
    )
    assert response.status_code == 201, response.text


def test_subtasks_assigned_to_me_count_as_my_work(
    client: TestClient, lead: Account, member: Account, project: dict, add_task: Callable
) -> None:
    """Found while finishing goal 4: a subtask assigned to someone other than its
    task's assignee appeared nowhere on their dashboard."""
    task = add_task(project["id"], title="Launch", assignee_id=lead.id)
    _add_subtask(client, member, task["id"], assignee_id=member.id, due_date=_days(-2))
    _add_subtask(client, member, task["id"], assignee_id=member.id, due_date=_days(3))
    _add_subtask(client, member, task["id"], assignee_id=member.id)  # undated
    _add_subtask(client, member, task["id"], assignee_id=member.id, status="done")
    _add_subtask(client, member, task["id"], assignee_id=lead.id, due_date=_days(1))

    mine = _dashboard(client, member)["my_work"]
    assert mine["open"] == 0  # no tasks of my own
    assert (mine["subtasks_open"], mine["subtasks_overdue"], mine["subtasks_due_soon"]) == (3, 1, 1)
    assert [
        (s["due_date"], s["task_title"], s["project_name"]) for s in mine["upcoming_subtasks"]
    ] == [
        (_days(-2), "Launch", "Website"),
        (_days(3), "Launch", "Website"),
    ]
    assert mine["upcoming_subtasks"][0]["task_id"] == task["id"]


def test_my_upcoming_subtasks_are_capped(
    client: TestClient, member: Account, project: dict, add_task: Callable
) -> None:
    task = add_task(project["id"])
    for n in range(UPCOMING_LIMIT + 3):
        _add_subtask(client, member, task["id"], assignee_id=member.id, due_date=_days(n))
    mine = _dashboard(client, member)["my_work"]
    assert mine["subtasks_open"] == UPCOMING_LIMIT + 3
    assert [s["due_date"] for s in mine["upcoming_subtasks"]] == [
        _days(n) for n in range(UPCOMING_LIMIT)
    ]


def test_workload_counts_open_subtasks(
    client: TestClient, lead: Account, member: Account, project: dict, add_task: Callable
) -> None:
    task = add_task(project["id"], assignee_id=lead.id)
    _add_subtask(client, member, task["id"], assignee_id=member.id)
    _add_subtask(client, member, task["id"], assignee_id=member.id)
    _add_subtask(client, member, task["id"], assignee_id=member.id, status="done")
    rows = {w["user"]["id"]: w for w in _dashboard(client, lead)["workload"]}
    assert (rows[member.id]["open"], rows[member.id]["open_subtasks"]) == (0, 2)
    assert (rows[lead.id]["open"], rows[lead.id]["open_subtasks"]) == (1, 0)


def test_subtasks_in_another_teams_project_are_not_shown(
    client: TestClient, member: Account, outsider: Account, project: dict, add_task: Callable
) -> None:
    task = add_task(project["id"])
    _add_subtask(client, member, task["id"], assignee_id=member.id, due_date=_days(1))
    mine = _dashboard(client, outsider)["my_work"]
    assert (mine["subtasks_open"], mine["upcoming_subtasks"]) == (0, [])


# ------------------------------------------- completion statistics (2026-11)


def _set(session_factory: sessionmaker[Session], task_id: int, **values) -> None:
    """Write columns straight into a task row (completion times can't be set
    through the API, which stamps them itself)."""
    db = session_factory()
    try:
        db.execute(update(Task).where(Task.id == task_id).values(**values))
        db.commit()
    finally:
        db.close()


def test_overall_completion_counts_tasks_and_subtasks(
    client: TestClient, lead: Account, member: Account, project: dict, add_task: Callable
) -> None:
    add_task(project["id"], status="done")
    add_task(project["id"], status="done")
    add_task(project["id"], status="in_progress")
    task = add_task(project["id"])
    for status in ("done", "todo"):
        client.post(
            f"/tasks/{task['id']}/subtasks",
            json={"title": "Step", "status": status},
            headers=member.headers,
        )
    overview = _dashboard(client, lead)["overview"]
    assert overview["percent_complete"] == 50.0
    assert overview["subtasks"] == {"todo": 1, "in_progress": 0, "done": 1, "total": 2}


def test_on_time_and_late_completions(
    client: TestClient,
    lead: Account,
    project: dict,
    add_task: Callable,
    session_factory: sessionmaker[Session],
) -> None:
    now = utcnow()
    on_time = add_task(project["id"], status="done")
    late = add_task(project["id"], status="done")
    old_style = add_task(project["id"], status="done")  # a date but no exact time
    no_deadline = add_task(project["id"], status="done")
    add_task(project["id"], due_date=_days(-3))  # overdue but not done: neither
    _set(session_factory, on_time["id"], due_at=now + timedelta(hours=1), completed_at=now)
    _set(session_factory, late["id"], due_at=now - timedelta(days=2), completed_at=now)
    _set(
        session_factory,
        old_style["id"],
        due_at=None,
        due_date=(now - timedelta(days=1)).date(),
        completed_at=now - timedelta(days=3),
    )
    assert no_deadline["due_date"] is None

    overview = _dashboard(client, lead)["overview"]
    assert (overview["completed_on_time"], overview["completed_late"]) == (2, 1)


def test_completions_per_week_cover_the_last_six_weeks(
    client: TestClient,
    lead: Account,
    project: dict,
    add_task: Callable,
    session_factory: sessionmaker[Session],
) -> None:
    now = utcnow()
    for days_ago in (1, 8, 9, 40, 50):  # 50 days ago is outside the six weeks
        task = add_task(project["id"], status="done")
        _set(session_factory, task["id"], completed_at=now - timedelta(days=days_ago))
    weeks = _dashboard(client, lead)["overview"]["completed_by_week"]
    assert len(weeks) == TREND_WEEKS
    assert [w["done"] for w in weeks] == [1, 0, 0, 0, 2, 1]  # oldest first
    assert weeks[-1]["ends"] == now.date().isoformat()
    assert weeks[0]["ends"] == (now - timedelta(days=35)).date().isoformat()


def test_per_project_completion_details(
    client: TestClient,
    lead: Account,
    member: Account,
    project: dict,
    add_task: Callable,
    session_factory: sessionmaker[Session],
) -> None:
    add_task(project["id"], status="done")  # finished just now
    old = add_task(project["id"], status="done")
    _set(session_factory, old["id"], completed_at=utcnow() - timedelta(days=RECENT_DAYS + 2))
    add_task(project["id"], due_date=_days(2))  # due soon, unassigned
    mine = add_task(project["id"], assignee_id=member.id)
    client.post(
        f"/tasks/{mine['id']}/subtasks",
        json={"title": "Step", "status": "done"},
        headers=member.headers,
    )
    [stats] = _dashboard(client, lead)["projects"]
    assert stats["subtasks"] == {"todo": 0, "in_progress": 0, "done": 1, "total": 1}
    assert stats["due_soon"] == 1
    assert stats["completed_recently"] == 1
    assert stats["unassigned_open"] == 1
    assert stats["percent_complete"] == 50.0
