"""Tests for per-project leads (decided 2026-11-28).

The team's lead or an admin picks one team member to lead a project. That
person runs that one project like a team lead -- rename, complete/reopen,
delete its tasks and subtasks -- but can't delete it, choose a different
project lead, or touch the team's other projects.

Fixtures (conftest.py): Lena (``lead``) leads team Alpha, Max (``member``) is
on it; Pia (``pia``) joins it here; Ada (``admin``) and Olga (``outsider``)
are not on it.
"""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from tests.server.conftest import Account


@pytest.fixture
def pia(client: TestClient, lead: Account, team: dict, make_account: Callable) -> Account:
    """A second plain member of the team."""
    pia = make_account("Pia")
    response = client.post(
        f"/teams/{team['id']}/members", json={"email": pia.email}, headers=lead.headers
    )
    assert response.status_code == 201, response.text
    return pia


@pytest.fixture
def project(client: TestClient, lead: Account, member: Account, team: dict) -> dict:
    """Website, led by Max."""
    response = client.post(
        f"/teams/{team['id']}/projects",
        json={"name": "Website", "lead_id": member.id},
        headers=lead.headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def other_project(client: TestClient, lead: Account, team: dict) -> dict:
    """Brochure: same team, no project lead."""
    return client.post(
        f"/teams/{team['id']}/projects", json={"name": "Brochure"}, headers=lead.headers
    ).json()


def _task(client: TestClient, headers: dict, project_id: int) -> dict:
    response = client.post(
        f"/projects/{project_id}/tasks", json={"title": "Draft"}, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_a_project_is_created_with_its_lead(project: dict, member: Account) -> None:
    assert project["lead"]["id"] == member.id
    assert project["lead"]["name"] == "Max"


def test_projects_start_without_a_lead(other_project: dict) -> None:
    assert other_project["lead"] is None


def test_the_project_lead_renames_completes_and_reopens_it(
    client: TestClient, member: Account, project: dict
) -> None:
    url = f"/projects/{project['id']}"
    for change in ({"name": "New Site"}, {"status": "completed"}, {"status": "active"}):
        response = client.patch(url, json=change, headers=member.headers)
        assert response.status_code == 200, response.text
    assert client.get(url, headers=member.headers).json()["name"] == "New Site"


def test_the_project_lead_deletes_its_tasks_and_subtasks(
    client: TestClient, member: Account, project: dict
) -> None:
    task = _task(client, member.headers, project["id"])
    sub = client.post(
        f"/tasks/{task['id']}/subtasks", json={"title": "s"}, headers=member.headers
    ).json()["subtasks"][0]
    assert client.delete(f"/subtasks/{sub['id']}", headers=member.headers).status_code == 204
    assert client.delete(f"/tasks/{task['id']}", headers=member.headers).status_code == 204


def test_the_project_lead_cannot_delete_the_project(
    client: TestClient, member: Account, project: dict
) -> None:
    response = client.delete(f"/projects/{project['id']}", headers=member.headers)
    assert response.status_code == 403


def test_the_project_lead_cannot_hand_the_project_on(
    client: TestClient, member: Account, pia: Account, project: dict
) -> None:
    url = f"/projects/{project['id']}"
    for lead_id in (pia.id, None):
        response = client.patch(url, json={"lead_id": lead_id}, headers=member.headers)
        assert response.status_code == 403
    assert client.get(url, headers=member.headers).json()["lead"]["id"] == member.id


def test_the_project_lead_has_no_say_over_other_projects(
    client: TestClient, lead: Account, member: Account, other_project: dict
) -> None:
    url = f"/projects/{other_project['id']}"
    assert client.patch(url, json={"name": "x"}, headers=member.headers).status_code == 403
    task = _task(client, lead.headers, other_project["id"])
    assert client.delete(f"/tasks/{task['id']}", headers=member.headers).status_code == 403


def test_another_member_still_cannot_run_the_project(
    client: TestClient, pia: Account, project: dict
) -> None:
    url = f"/projects/{project['id']}"
    response = client.patch(url, json={"name": "Mine"}, headers=pia.headers)
    assert response.status_code == 403
    assert "project's lead" in response.json()["detail"]
    task = _task(client, pia.headers, project["id"])
    assert client.delete(f"/tasks/{task['id']}", headers=pia.headers).status_code == 403


@pytest.mark.parametrize("who", ["lead", "admin"])
def test_the_team_lead_or_an_admin_choose_and_clear_the_project_lead(
    client: TestClient, request: pytest.FixtureRequest, pia: Account, project: dict, who: str
) -> None:
    headers = request.getfixturevalue(who).headers
    url = f"/projects/{project['id']}"
    body = client.patch(url, json={"lead_id": pia.id}, headers=headers).json()
    assert body["lead"]["id"] == pia.id
    body = client.patch(url, json={"lead_id": None}, headers=headers).json()
    assert body["lead"] is None


def test_the_project_lead_must_be_on_the_team(
    client: TestClient, lead: Account, outsider: Account, team: dict, project: dict
) -> None:
    response = client.patch(
        f"/projects/{project['id']}", json={"lead_id": outsider.id}, headers=lead.headers
    )
    assert response.status_code == 422
    response = client.post(
        f"/teams/{team['id']}/projects",
        json={"name": "x", "lead_id": 999_999},
        headers=lead.headers,
    )
    assert response.status_code == 422


def test_leaving_the_team_stops_someone_leading_its_projects(
    client: TestClient, lead: Account, member: Account, team: dict, project: dict
) -> None:
    response = client.delete(f"/teams/{team['id']}/members/{member.id}", headers=lead.headers)
    assert response.status_code == 204, response.text
    body = client.get(f"/projects/{project['id']}", headers=lead.headers).json()
    assert body["lead"] is None


def test_a_project_lead_on_a_completed_project_can_reopen_but_not_delete_work(
    client: TestClient, member: Account, project: dict
) -> None:
    task = _task(client, member.headers, project["id"])
    url = f"/projects/{project['id']}"
    client.patch(url, json={"status": "completed"}, headers=member.headers)
    assert client.delete(f"/tasks/{task['id']}", headers=member.headers).status_code == 409
    assert client.patch(url, json={"status": "active"}, headers=member.headers).status_code == 200
