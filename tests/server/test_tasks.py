"""Tests for tasks and subtasks (context.md goals #4-6).

Uses the shared fixtures from conftest.py: Lena (``lead``) leads team Alpha,
Max (``member``) is on it, Ada (``admin``) and Olga (``outsider``) are not.
"""

from collections.abc import Callable
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from server.schemas.task import MAX_TASK_DESCRIPTION_LENGTH, MAX_TITLE_LENGTH
from server.services.dashboard_service import local_today
from server.services.task_service import utcnow
from shared.statuses import IN_PROGRESS_PERCENT
from tests.server.conftest import Account


@pytest.fixture
def project(client: TestClient, lead: Account, team: dict) -> dict:
    response = client.post(
        f"/teams/{team['id']}/projects", json={"name": "Website"}, headers=lead.headers
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def task(client: TestClient, member: Account, project: dict) -> dict:
    """A task Max created, assigned to Max."""
    response = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "Write homepage", "assignee_id": member.id},
        headers=member.headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def _patch(client: TestClient, headers: dict, task_id: int, **fields) -> dict:
    response = client.patch(f"/tasks/{task_id}", json=fields, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# --------------------------------------------------------------------- create


def test_any_member_can_create_a_task_with_sensible_defaults(
    client: TestClient, member: Account, project: dict
) -> None:
    response = client.post(
        f"/projects/{project['id']}/tasks", json={"title": "  Logo  "}, headers=member.headers
    )
    assert response.status_code == 201
    body = response.json()
    assert body["title"] == "Logo"
    assert body["status"] == "todo"
    assert body["assignee"] is None
    assert body["due_date"] is None
    assert body["completed_at"] is None
    assert body["subtasks"] == []
    assert (body["subtasks_done"], body["subtasks_total"]) == (0, 0)


def test_a_task_can_be_created_with_every_field(
    client: TestClient, member: Account, lead: Account, project: dict
) -> None:
    body = client.post(
        f"/projects/{project['id']}/tasks",
        json={
            "title": "Logo",
            "description": "SVG please",
            "assignee_id": lead.id,
            "due_date": "2030-01-31",
            "status": "in_progress",
        },
        headers=member.headers,
    ).json()
    assert body["description"] == "SVG please"
    assert body["assignee"]["id"] == lead.id
    assert body["due_date"] == "2030-01-31"
    assert body["status"] == "in_progress"


def test_a_task_created_as_done_records_when(
    client: TestClient, member: Account, project: dict
) -> None:
    body = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "Already done", "status": "done"},
        headers=member.headers,
    ).json()
    assert body["completed_at"] is not None


def test_a_past_due_date_is_allowed(client: TestClient, member: Account, project: dict) -> None:
    response = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "Backfilled", "due_date": "2020-01-01"},
        headers=member.headers,
    )
    assert response.status_code == 201


def test_a_blank_description_is_stored_as_none(
    client: TestClient, member: Account, project: dict
) -> None:
    body = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "x", "description": "   "},
        headers=member.headers,
    ).json()
    assert body["description"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"title": ""},
        {"title": "   "},
        {"title": "a" * (MAX_TITLE_LENGTH + 1)},
        {"title": "x", "description": "a" * (MAX_TASK_DESCRIPTION_LENGTH + 1)},
        {"title": "x", "status": "blocked"},
        {"title": "x", "status": "DONE"},
        {"title": "x", "due_date": "31/01/2030"},
        {"title": "x", "due_date": "2030-02-30"},
        {"title": "x", "assignee_id": "max"},
        {},
    ],
    ids=[
        "empty-title",
        "blank-title",
        "long-title",
        "long-description",
        "unknown-status",
        "wrong-case-status",
        "bad-date-format",
        "impossible-date",
        "non-numeric-assignee",
        "missing-title",
    ],
)
def test_invalid_task_bodies_are_rejected(
    client: TestClient, member: Account, project: dict, payload: dict
) -> None:
    response = client.post(f"/projects/{project['id']}/tasks", json=payload, headers=member.headers)
    assert response.status_code == 422


def test_a_task_cannot_be_assigned_to_a_non_member(
    client: TestClient, member: Account, outsider: Account, project: dict
) -> None:
    response = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "x", "assignee_id": outsider.id},
        headers=member.headers,
    )
    assert response.status_code == 422
    assert "member" in response.json()["detail"]


def test_a_missing_user_id_gets_the_same_error_as_a_non_member(
    client: TestClient, member: Account, outsider: Account, project: dict
) -> None:
    url = f"/projects/{project['id']}/tasks"
    real = client.post(url, json={"title": "x", "assignee_id": outsider.id}, headers=member.headers)
    fake = client.post(url, json={"title": "x", "assignee_id": 99999}, headers=member.headers)
    assert real.status_code == fake.status_code == 422
    assert real.json() == fake.json()


def test_an_admin_not_on_the_team_can_create_tasks_but_not_be_assigned(
    client: TestClient, admin: Account, project: dict
) -> None:
    url = f"/projects/{project['id']}/tasks"
    assert client.post(url, json={"title": "x"}, headers=admin.headers).status_code == 201
    response = client.post(url, json={"title": "x", "assignee_id": admin.id}, headers=admin.headers)
    assert response.status_code == 422


def test_a_non_member_cannot_create_tasks(
    client: TestClient, outsider: Account, project: dict
) -> None:
    response = client.post(
        f"/projects/{project['id']}/tasks", json={"title": "x"}, headers=outsider.headers
    )
    assert response.status_code == 404


# ----------------------------------------------------------------- list / view


def test_tasks_are_listed_soonest_due_first_with_undated_last(
    client: TestClient, member: Account, project: dict
) -> None:
    url = f"/projects/{project['id']}/tasks"
    for title, due in [("none", None), ("late", "2030-03-01"), ("soon", "2030-01-01")]:
        client.post(url, json={"title": title, "due_date": due}, headers=member.headers)

    titles = [t["title"] for t in client.get(url, headers=member.headers).json()]
    assert titles == ["soon", "late", "none"]


def test_tasks_can_be_filtered_by_status_and_assignee(
    client: TestClient, member: Account, lead: Account, project: dict
) -> None:
    url = f"/projects/{project['id']}/tasks"
    client.post(url, json={"title": "a", "status": "done"}, headers=member.headers)
    client.post(url, json={"title": "b", "assignee_id": lead.id}, headers=member.headers)
    client.post(
        url, json={"title": "c", "assignee_id": lead.id, "status": "done"}, headers=member.headers
    )

    def titles(params: dict) -> list[str]:
        return [t["title"] for t in client.get(url, params=params, headers=member.headers).json()]

    assert titles({"status": "done"}) == ["a", "c"]
    assert titles({"assignee_id": lead.id}) == ["b", "c"]
    assert titles({"status": "done", "assignee_id": lead.id}) == ["c"]
    assert client.get(url, params={"status": "nope"}, headers=member.headers).status_code == 422


def test_a_non_member_cannot_see_a_task(client: TestClient, outsider: Account, task: dict) -> None:
    hidden = client.get(f"/tasks/{task['id']}", headers=outsider.headers)
    missing = client.get("/tasks/99999", headers=outsider.headers)
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()


def test_a_non_member_cannot_list_a_projects_tasks(
    client: TestClient, outsider: Account, project: dict
) -> None:
    response = client.get(f"/projects/{project['id']}/tasks", headers=outsider.headers)
    assert response.status_code == 404


# --------------------------------------------------------------------- update


def test_patch_changes_only_the_fields_sent(
    client: TestClient, member: Account, task: dict
) -> None:
    body = _patch(client, member.headers, task["id"], title="Write the homepage")
    assert body["title"] == "Write the homepage"
    assert body["assignee"]["id"] == member.id
    assert body["status"] == "todo"


def test_null_unassigns_and_clears_the_due_date(
    client: TestClient, member: Account, task: dict
) -> None:
    _patch(client, member.headers, task["id"], due_date="2030-01-01")
    body = _patch(client, member.headers, task["id"], assignee_id=None, due_date=None)
    assert body["assignee"] is None
    assert body["due_date"] is None


def test_any_member_can_reassign_to_another_member(
    client: TestClient, member: Account, lead: Account, task: dict
) -> None:
    assert _patch(client, member.headers, task["id"], assignee_id=lead.id)["assignee"]["id"] == (
        lead.id
    )


def test_reassigning_to_a_non_member_is_rejected_and_changes_nothing(
    client: TestClient, member: Account, outsider: Account, task: dict
) -> None:
    response = client.patch(
        f"/tasks/{task['id']}",
        json={"assignee_id": outsider.id, "title": "sneaky"},
        headers=member.headers,
    )
    assert response.status_code == 422
    body = client.get(f"/tasks/{task['id']}", headers=member.headers).json()
    assert body["assignee"]["id"] == member.id
    assert body["title"] == "Write homepage"


@pytest.mark.parametrize(
    "payload",
    [{"title": None}, {"status": None}, {"title": ""}, {"status": "blocked"}],
    ids=["null-title", "null-status", "empty-title", "unknown-status"],
)
def test_invalid_updates_are_rejected(
    client: TestClient, member: Account, task: dict, payload: dict
) -> None:
    response = client.patch(f"/tasks/{task['id']}", json=payload, headers=member.headers)
    assert response.status_code == 422


def test_an_empty_patch_changes_nothing(client: TestClient, member: Account, task: dict) -> None:
    body = _patch(client, member.headers, task["id"])
    assert body["title"] == task["title"]


def test_a_non_member_cannot_update_a_task(
    client: TestClient, outsider: Account, task: dict
) -> None:
    response = client.patch(f"/tasks/{task['id']}", json={"title": "x"}, headers=outsider.headers)
    assert response.status_code == 404


# ------------------------------------------------------------- completed_at


def test_completed_at_is_set_when_done_and_cleared_when_reopened(
    client: TestClient, member: Account, task: dict
) -> None:
    done = _patch(client, member.headers, task["id"], status="done")
    assert done["completed_at"] is not None

    reopened = _patch(client, member.headers, task["id"], status="in_progress")
    assert reopened["completed_at"] is None

    done_again = _patch(client, member.headers, task["id"], status="done")
    assert done_again["completed_at"] is not None


def test_saving_done_again_keeps_the_original_completion_time(
    client: TestClient, member: Account, task: dict
) -> None:
    first = _patch(client, member.headers, task["id"], status="done")["completed_at"]
    again = _patch(client, member.headers, task["id"], status="done", title="renamed")
    assert again["completed_at"] == first


def test_completed_at_is_a_recent_utc_time(client: TestClient, member: Account, task: dict) -> None:
    stamp = datetime.fromisoformat(
        _patch(client, member.headers, task["id"], status="done")["completed_at"]
    )
    now = utcnow()
    assert now - timedelta(minutes=1) <= stamp <= now + timedelta(seconds=1)


# --------------------------------------------------------------------- delete


def test_the_lead_deletes_a_task_and_its_subtasks(
    client: TestClient, lead: Account, member: Account, task: dict
) -> None:
    sub = client.post(
        f"/tasks/{task['id']}/subtasks", json={"title": "step"}, headers=member.headers
    ).json()["subtasks"][0]

    assert client.delete(f"/tasks/{task['id']}", headers=lead.headers).status_code == 204
    assert client.get(f"/tasks/{task['id']}", headers=lead.headers).status_code == 404
    assert client.delete(f"/subtasks/{sub['id']}", headers=lead.headers).status_code == 404


def test_a_plain_member_cannot_delete_a_task_even_their_own(
    client: TestClient, member: Account, task: dict
) -> None:
    assert client.delete(f"/tasks/{task['id']}", headers=member.headers).status_code == 403


def test_an_admin_can_delete_any_task(client: TestClient, admin: Account, task: dict) -> None:
    assert client.delete(f"/tasks/{task['id']}", headers=admin.headers).status_code == 204


def test_a_non_member_deleting_a_task_gets_404(
    client: TestClient, outsider: Account, task: dict
) -> None:
    assert client.delete(f"/tasks/{task['id']}", headers=outsider.headers).status_code == 404


# ------------------------------------------------------------------- subtasks


def test_subtasks_are_added_and_progress_is_reported(
    client: TestClient, member: Account, lead: Account, task: dict
) -> None:
    url = f"/tasks/{task['id']}/subtasks"
    client.post(url, json={"title": "draft"}, headers=member.headers)
    body = client.post(
        url,
        json={"title": "review", "assignee_id": lead.id, "due_date": "2030-01-01"},
        headers=member.headers,
    ).json()

    assert [s["title"] for s in body["subtasks"]] == ["draft", "review"]
    assert body["subtasks"][1]["assignee"]["id"] == lead.id
    assert (body["subtasks_done"], body["subtasks_total"]) == (0, 2)

    first = body["subtasks"][0]["id"]
    body = client.patch(
        f"/subtasks/{first}", json={"status": "done"}, headers=member.headers
    ).json()
    assert (body["subtasks_done"], body["subtasks_total"]) == (1, 2)


def test_subtask_progress_shows_in_the_task_list(
    client: TestClient, member: Account, project: dict, task: dict
) -> None:
    client.post(
        f"/tasks/{task['id']}/subtasks",
        json={"title": "s", "status": "done"},
        headers=member.headers,
    )
    [listed] = client.get(f"/projects/{project['id']}/tasks", headers=member.headers).json()
    assert (listed["subtasks_done"], listed["subtasks_total"]) == (1, 1)
    assert "subtasks" not in listed


def test_a_subtask_cannot_be_assigned_to_a_non_member(
    client: TestClient, member: Account, outsider: Account, task: dict
) -> None:
    url = f"/tasks/{task['id']}/subtasks"
    response = client.post(
        url, json={"title": "s", "assignee_id": outsider.id}, headers=member.headers
    )
    assert response.status_code == 422

    sub_id = client.post(url, json={"title": "s"}, headers=member.headers).json()["subtasks"][0][
        "id"
    ]
    response = client.patch(
        f"/subtasks/{sub_id}", json={"assignee_id": outsider.id}, headers=member.headers
    )
    assert response.status_code == 422


def test_subtask_null_and_invalid_updates(client: TestClient, member: Account, task: dict) -> None:
    sub_id = client.post(
        f"/tasks/{task['id']}/subtasks",
        json={"title": "s", "assignee_id": member.id, "due_date": "2030-01-01"},
        headers=member.headers,
    ).json()["subtasks"][0]["id"]
    url = f"/subtasks/{sub_id}"

    cleared = client.patch(
        url, json={"assignee_id": None, "due_date": None}, headers=member.headers
    ).json()["subtasks"][0]
    assert cleared["assignee"] is None and cleared["due_date"] is None

    assert client.patch(url, json={"title": None}, headers=member.headers).status_code == 422
    assert client.patch(url, json={"status": "nope"}, headers=member.headers).status_code == 422


def test_only_the_lead_or_an_admin_deletes_subtasks(
    client: TestClient, lead: Account, member: Account, outsider: Account, task: dict
) -> None:
    sub_id = client.post(
        f"/tasks/{task['id']}/subtasks", json={"title": "s"}, headers=member.headers
    ).json()["subtasks"][0]["id"]
    url = f"/subtasks/{sub_id}"

    assert client.delete(url, headers=outsider.headers).status_code == 404
    assert client.delete(url, headers=member.headers).status_code == 403
    assert client.delete(url, headers=lead.headers).status_code == 204
    assert client.get(f"/tasks/{task['id']}", headers=lead.headers).json()["subtasks"] == []


def test_a_non_member_cannot_touch_subtasks(
    client: TestClient, member: Account, outsider: Account, task: dict
) -> None:
    sub_id = client.post(
        f"/tasks/{task['id']}/subtasks", json={"title": "s"}, headers=member.headers
    ).json()["subtasks"][0]["id"]

    assert (
        client.post(
            f"/tasks/{task['id']}/subtasks", json={"title": "x"}, headers=outsider.headers
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/subtasks/{sub_id}", json={"title": "x"}, headers=outsider.headers
        ).status_code
        == 404
    )
    assert client.patch(
        "/subtasks/99999", json={"title": "x"}, headers=member.headers
    ).status_code == (404)


# ------------------------------------------------- leaving a team unassigns


def test_leaving_a_team_unassigns_tasks_and_subtasks_there_only(
    client: TestClient,
    lead: Account,
    member: Account,
    make_account: Callable[..., Account],
    team: dict,
    project: dict,
    task: dict,
) -> None:
    # Max also belongs to a second team, Beta, with work assigned to him there.
    beta_lead = make_account("Bea", "project_lead")
    beta = client.post("/teams", json={"name": "Beta"}, headers=beta_lead.headers).json()
    client.post(
        f"/teams/{beta['id']}/members", json={"email": member.email}, headers=beta_lead.headers
    )
    beta_project = client.post(
        f"/teams/{beta['id']}/projects", json={"name": "B"}, headers=beta_lead.headers
    ).json()
    beta_task = client.post(
        f"/projects/{beta_project['id']}/tasks",
        json={"title": "beta work", "assignee_id": member.id},
        headers=beta_lead.headers,
    ).json()

    # In Alpha, Max has the task fixture plus an assigned subtask.
    sub_id = client.post(
        f"/tasks/{task['id']}/subtasks",
        json={"title": "s", "assignee_id": member.id},
        headers=member.headers,
    ).json()["subtasks"][0]["id"]

    # Max leaves Alpha.
    response = client.delete(f"/teams/{team['id']}/members/{member.id}", headers=member.headers)
    assert response.status_code == 204

    alpha_task = client.get(f"/tasks/{task['id']}", headers=lead.headers).json()
    assert alpha_task["assignee"] is None
    assert next(s for s in alpha_task["subtasks"] if s["id"] == sub_id)["assignee"] is None

    # His Beta work is untouched.
    beta_after = client.get(f"/tasks/{beta_task['id']}", headers=beta_lead.headers).json()
    assert beta_after["assignee"]["id"] == member.id


def test_being_removed_by_the_lead_also_unassigns(
    client: TestClient, lead: Account, member: Account, team: dict, task: dict
) -> None:
    client.delete(f"/teams/{team['id']}/members/{member.id}", headers=lead.headers)
    assert client.get(f"/tasks/{task['id']}", headers=lead.headers).json()["assignee"] is None


def test_other_peoples_assignments_survive_someone_leaving(
    client: TestClient, lead: Account, member: Account, team: dict, project: dict
) -> None:
    leads_task = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "lena's", "assignee_id": lead.id},
        headers=lead.headers,
    ).json()
    client.delete(f"/teams/{team['id']}/members/{member.id}", headers=member.headers)
    body = client.get(f"/tasks/{leads_task['id']}", headers=lead.headers).json()
    assert body["assignee"]["id"] == lead.id


# ---------------------------------------------------------------------- login


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("post", "/projects/1/tasks"),
        ("get", "/projects/1/tasks"),
        ("get", "/tasks/1"),
        ("patch", "/tasks/1"),
        ("delete", "/tasks/1"),
        ("post", "/tasks/1/subtasks"),
        ("patch", "/subtasks/1"),
        ("delete", "/subtasks/1"),
    ],
)
def test_every_task_route_requires_login(client: TestClient, method: str, url: str) -> None:
    assert client.request(method.upper(), url, json={"title": "x"}).status_code == 401


def test_due_dates_round_trip_as_plain_dates(
    client: TestClient, member: Account, project: dict
) -> None:
    today = local_today().isoformat()
    body = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "x", "due_date": today},
        headers=member.headers,
    ).json()
    assert body["due_date"] == today


@pytest.mark.parametrize("title", ["\u200b", "\u200b\u2060 ", "\x00", "\u202e"])
def test_an_invisible_title_is_refused(
    client: TestClient, member: Account, project: dict, task: dict, title: str
) -> None:
    """Found by stress testing: titles made only of invisible or control characters were saved."""
    url = f"/projects/{project['id']}/tasks"
    assert client.post(url, json={"title": title}, headers=member.headers).status_code == 422
    patch = client.patch(f"/tasks/{task['id']}", json={"title": title}, headers=member.headers)
    assert patch.status_code == 422
    sub = client.post(
        f"/tasks/{task['id']}/subtasks", json={"title": title}, headers=member.headers
    )
    assert sub.status_code == 422


def test_invisible_characters_are_removed_from_titles(
    client: TestClient, member: Account, project: dict
) -> None:
    response = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "Wri\u200bte\x00 copy\u202e"},
        headers=member.headers,
    )
    assert response.status_code == 201
    assert response.json()["title"] == "Write copy"


def test_task_listings_say_who_holds_the_subtasks(
    client: TestClient, lead: Account, member: Account, project: dict, task: dict
) -> None:
    """So the client can show someone the work assigned to them inside other tasks."""
    url = f"/tasks/{task['id']}/subtasks"
    for assignee in (member.id, lead.id, member.id, None):
        client.post(url, json={"title": "Step", "assignee_id": assignee}, headers=member.headers)
    listed = client.get(f"/projects/{project['id']}/tasks", headers=member.headers).json()
    assert listed[0]["subtask_assignee_ids"] == sorted({member.id, lead.id})
    detail = client.get(f"/tasks/{task['id']}", headers=member.headers).json()
    assert detail["subtask_assignee_ids"] == sorted({member.id, lead.id})


# ------------------------------------- no silent overwrites (decided 2026-10-26)


def test_each_save_moves_the_version_on(client: TestClient, member: Account, task: dict) -> None:
    assert task["version"] == 1
    saved = client.patch(
        f"/tasks/{task['id']}", json={"title": "Renamed", "version": 1}, headers=member.headers
    )
    assert saved.status_code == 200
    assert saved.json()["version"] == 2


def test_a_save_from_an_old_version_is_refused_and_changes_nothing(
    client: TestClient, lead: Account, member: Account, task: dict
) -> None:
    """Two people open the same task; the second to save must not silently
    overwrite the first."""
    first = client.patch(
        f"/tasks/{task['id']}", json={"title": "Lena's title", "version": 1}, headers=lead.headers
    )
    assert first.status_code == 200
    second = client.patch(
        f"/tasks/{task['id']}", json={"title": "Max's title", "version": 1}, headers=member.headers
    )
    assert second.status_code == 409
    assert "Someone else changed this task" in second.json()["detail"]
    current = client.get(f"/tasks/{task['id']}", headers=member.headers).json()
    assert (current["title"], current["version"]) == ("Lena's title", 2)
    # Saving again from the version they now see goes through.
    retry = client.patch(
        f"/tasks/{task['id']}", json={"title": "Max's title", "version": 2}, headers=member.headers
    )
    assert retry.status_code == 200


def test_a_save_without_a_version_still_works(
    client: TestClient, member: Account, task: dict
) -> None:
    """Quick status changes and older clients don't send a version."""
    client.patch(f"/tasks/{task['id']}", json={"title": "A"}, headers=member.headers)
    response = client.patch(f"/tasks/{task['id']}", json={"status": "done"}, headers=member.headers)
    assert response.status_code == 200
    assert response.json()["version"] == 3


@pytest.mark.parametrize("version", [0, -1, "two"])
def test_a_nonsense_version_is_rejected(
    client: TestClient, member: Account, task: dict, version: object
) -> None:
    response = client.patch(
        f"/tasks/{task['id']}", json={"title": "x", "version": version}, headers=member.headers
    )
    assert response.status_code == 422


def test_subtasks_have_versions_too(
    client: TestClient, lead: Account, member: Account, task: dict
) -> None:
    sub = client.post(
        f"/tasks/{task['id']}/subtasks", json={"title": "Step"}, headers=member.headers
    ).json()["subtasks"][0]
    assert sub["version"] == 1
    url = f"/subtasks/{sub['id']}"
    assert (
        client.patch(url, json={"title": "Lena", "version": 1}, headers=lead.headers).status_code
        == 200
    )
    stale = client.patch(url, json={"title": "Max", "version": 1}, headers=member.headers)
    assert stale.status_code == 409
    assert "Someone else changed this subtask" in stale.json()["detail"]
    # A quick tick (no version) still goes through.
    assert client.patch(url, json={"status": "done"}, headers=member.headers).status_code == 200
    [current] = client.get(f"/tasks/{task['id']}", headers=member.headers).json()["subtasks"]
    assert (current["title"], current["status"], current["version"]) == ("Lena", "done", 3)


# ------------------------------------------- completion slider (2026-11-28)


def test_a_new_task_starts_at_zero(task: dict) -> None:
    assert (task["status"], task["percent_complete"]) == ("todo", 0)


@pytest.mark.parametrize(
    ("percent", "status"),
    [(0, "todo"), (1, "in_progress"), (64, "in_progress"), (99, "in_progress"), (100, "done")],
)
def test_the_slider_sets_the_status(
    client: TestClient, member: Account, task: dict, percent: int, status: str
) -> None:
    body = _patch(client, member.headers, task["id"], percent_complete=percent)
    assert (body["percent_complete"], body["status"]) == (percent, status)
    assert (body["completed_at"] is not None) == (status == "done")


def test_the_status_moves_the_slider(client: TestClient, member: Account, task: dict) -> None:
    body = _patch(client, member.headers, task["id"], status="in_progress")
    assert body["percent_complete"] == IN_PROGRESS_PERCENT
    body = _patch(client, member.headers, task["id"], percent_complete=80)
    # Re-saving "in progress" keeps where the slider was.
    body = _patch(client, member.headers, task["id"], status="in_progress")
    assert body["percent_complete"] == 80
    body = _patch(client, member.headers, task["id"], status="done")
    assert body["percent_complete"] == 100
    # Reopening a finished task starts it half way, not at 100 %.
    body = _patch(client, member.headers, task["id"], status="in_progress")
    assert body["percent_complete"] == IN_PROGRESS_PERCENT
    body = _patch(client, member.headers, task["id"], status="todo")
    assert body["percent_complete"] == 0


def test_a_task_can_be_created_part_done(
    client: TestClient, member: Account, project: dict
) -> None:
    body = client.post(
        f"/projects/{project['id']}/tasks",
        json={"title": "Half", "percent_complete": 40},
        headers=member.headers,
    ).json()
    assert (body["status"], body["percent_complete"]) == ("in_progress", 40)


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "done", "percent_complete": 40},
        {"status": "todo", "percent_complete": 100},
        {"status": "in_progress", "percent_complete": 0},
    ],
)
def test_a_status_and_slider_that_disagree_are_refused(
    client: TestClient, member: Account, project: dict, task: dict, fields: dict
) -> None:
    response = client.patch(f"/tasks/{task['id']}", json=fields, headers=member.headers)
    assert response.status_code == 422
    assert "disagree" in response.json()["detail"]
    response = client.post(
        f"/projects/{project['id']}/tasks", json={"title": "x", **fields}, headers=member.headers
    )
    assert response.status_code == 422


def test_a_status_and_slider_that_agree_are_fine(
    client: TestClient, member: Account, task: dict
) -> None:
    body = _patch(client, member.headers, task["id"], status="in_progress", percent_complete=30)
    assert (body["status"], body["percent_complete"]) == ("in_progress", 30)


@pytest.mark.parametrize("percent", [-1, 101, 50.5, "half", None])
def test_a_nonsense_slider_value_is_rejected(
    client: TestClient, member: Account, task: dict, percent: object
) -> None:
    response = client.patch(
        f"/tasks/{task['id']}", json={"percent_complete": percent}, headers=member.headers
    )
    assert response.status_code == 422


def test_the_slider_shows_in_task_listings(
    client: TestClient, member: Account, project: dict, task: dict
) -> None:
    _patch(client, member.headers, task["id"], percent_complete=25)
    [listed] = client.get(f"/projects/{project['id']}/tasks", headers=member.headers).json()
    assert listed["percent_complete"] == 25


def test_the_slider_is_read_only_on_a_completed_project(
    client: TestClient, lead: Account, member: Account, project: dict, task: dict
) -> None:
    client.patch(f"/projects/{project['id']}", json={"status": "completed"}, headers=lead.headers)
    response = client.patch(
        f"/tasks/{task['id']}", json={"percent_complete": 50}, headers=member.headers
    )
    assert response.status_code == 409
