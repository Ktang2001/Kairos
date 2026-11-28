"""Tests for file conflicts: listing, comparing and deciding (2026-11-28).

The setup: Pia and Max (members of team Alpha, led by Lena) both change
"Budget/plan.xlsx" from the same starting point. Pia pushes first; Max's push
is parked as a conflict for Lena (the team lead), the project's lead or an
admin to decide. Max can see his own parked push but not decide it.
"""

import io
import shutil
from collections.abc import Callable
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from server.models.file_conflict import FileConflict
from server.services import document_pages
from server.services.conflict_service import both_name
from tests.server.conftest import Account
from tests.server.documents import make_docx, make_xlsx
from tests.server.git_clone import Clone

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git installed")

PLAN = "Budget/plan.xlsx"


@pytest.fixture
def pia(client: TestClient, lead: Account, team: dict, make_account: Callable) -> Account:
    pia = make_account("Pia")
    client.post(f"/teams/{team['id']}/members", json={"email": pia.email}, headers=lead.headers)
    return pia


@pytest.fixture
def project(client: TestClient, lead: Account, team: dict) -> dict:
    project = client.post(
        f"/teams/{team['id']}/projects", json={"name": "Website"}, headers=lead.headers
    ).json()
    client.post(f"/projects/{project['id']}/tasks", json={"title": "Budget"}, headers=lead.headers)
    return project


@pytest.fixture
def copies(client: TestClient, tmp_path: Path, project: dict, pia: Account, member: Account):
    """Pia's and Max's copies, both up to date with a first plan.xlsx."""
    pia_copy = Clone(client, pia, project["id"], tmp_path / "pia")
    max_copy = Clone(client, member, project["id"], tmp_path / "max")
    pia_copy.pull()
    pia_copy.write(PLAN, make_xlsx(10))
    pia_copy.commit("first plan")
    assert pia_copy.push().json()["outcome"] == "fast_forward"
    max_copy.pull()
    return pia_copy, max_copy


@pytest.fixture
def conflict(copies) -> dict:
    """Pia pushes 12; Max, from the same start, pushes 15 and a new notes file."""
    pia_copy, max_copy = copies
    pia_copy.write(PLAN, make_xlsx(12))
    pia_copy.commit("pia's numbers")
    pia_copy.push()
    max_copy.write(PLAN, make_xlsx(15, bold=True))
    max_copy.write("Budget/notes.docx", make_docx("Max wrote this"))
    max_copy.commit("max's numbers")
    body = max_copy.push().json()
    assert body["outcome"] == "conflict", body
    return body


def _cell(path: Path) -> tuple:
    """B1's value and whether it is bold (generated files differ byte for byte)."""
    cell = openpyxl.load_workbook(io.BytesIO(path.read_bytes()))["Budget"]["B1"]
    return cell.value, bool(cell.font.b)


def _detail(client: TestClient, who: Account, conflict_id: int) -> dict:
    response = client.get(f"/conflicts/{conflict_id}", headers=who.headers)
    assert response.status_code == 200, response.text
    return response.json()


def _decide(client: TestClient, who: Account, conflict_id: int, keep: str, **override):
    detail = _detail(client, who, conflict_id)
    choices = [
        {
            "path": f["path"],
            "keep": keep,
            "current_oid": f["current"]["oid"] if f["current"] else None,
            "incoming_oid": f["incoming"]["oid"] if f["incoming"] else None,
            **override,
        }
        for f in detail["files"]
    ]
    return client.post(
        f"/conflicts/{conflict_id}/resolve", json={"choices": choices}, headers=who.headers
    )


# -------------------------------------------------------------------- listing


def test_the_lead_sees_the_conflict_and_can_decide_it(
    client: TestClient, lead: Account, member: Account, project: dict, conflict: dict
) -> None:
    [listed] = client.get("/conflicts", headers=lead.headers).json()
    assert listed["id"] == conflict["conflict_id"]
    assert (listed["project_name"], listed["team_name"]) == ("Website", "Alpha")
    assert listed["submitted_by"]["id"] == member.id
    assert listed["file_paths"] == [PLAN]
    assert listed["can_resolve"] is True


def test_the_person_who_pushed_sees_it_waiting_but_cant_decide(
    client: TestClient, member: Account, conflict: dict
) -> None:
    [listed] = client.get("/conflicts", headers=member.headers).json()
    assert listed["can_resolve"] is False
    response = _decide(client, member, conflict["conflict_id"], "incoming")
    assert response.status_code == 403


def test_other_members_and_outsiders_dont_see_it(
    client: TestClient, pia: Account, outsider: Account, conflict: dict
) -> None:
    for who in (pia, outsider):
        assert client.get("/conflicts", headers=who.headers).json() == []
        assert (
            client.get(f"/conflicts/{conflict['conflict_id']}", headers=who.headers).status_code
            == 404
        )


def test_an_admin_sees_every_conflict(client: TestClient, admin: Account, conflict: dict) -> None:
    [listed] = client.get("/conflicts", headers=admin.headers).json()
    assert listed["can_resolve"] is True


def test_the_project_lead_can_decide_too(
    client: TestClient, lead: Account, pia: Account, project: dict, conflict: dict
) -> None:
    client.patch(f"/projects/{project['id']}", json={"lead_id": pia.id}, headers=lead.headers)
    [listed] = client.get("/conflicts", headers=pia.headers).json()
    assert listed["can_resolve"] is True
    assert _decide(client, pia, conflict["conflict_id"], "current").status_code == 200


# ---------------------------------------------------------------- the detail


def test_the_detail_shows_both_versions_of_each_file(
    client: TestClient, lead: Account, conflict: dict
) -> None:
    detail = _detail(client, lead, conflict["conflict_id"])
    [file] = detail["files"]
    assert (file["path"], file["kind"], file["compare_kind"]) == (
        PLAN,
        "both_changed",
        "spreadsheet",
    )
    assert file["current"]["changed_by"] == "Someone"  # who committed Pia's version
    assert file["current"]["size"] > 0 and file["incoming"]["size"] > 0
    assert file["current"]["oid"] != file["incoming"]["oid"]


def test_comparing_shows_the_changed_cells(
    client: TestClient, lead: Account, conflict: dict
) -> None:
    response = client.get(
        f"/conflicts/{conflict['conflict_id']}/compare",
        params={"path": PLAN},
        headers=lead.headers,
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["kind"] == "spreadsheet"
    assert result["sheets"][0]["changed"]["B1"] == {
        "kind": "value",
        "note": "12 -> 15; bold added",
    }


def test_each_version_can_be_downloaded_to_open(
    client: TestClient, lead: Account, conflict: dict
) -> None:
    url = f"/conflicts/{conflict['conflict_id']}/file"
    current = client.get(url, params={"path": PLAN, "side": "current"}, headers=lead.headers)
    incoming = client.get(url, params={"path": PLAN, "side": "incoming"}, headers=lead.headers)
    assert current.status_code == incoming.status_code == 200
    assert current.content.startswith(b"PK") and incoming.content.startswith(b"PK")
    assert current.content != incoming.content
    assert "plan.xlsx" in current.headers["content-disposition"]


@pytest.mark.parametrize("path", ["Budget/notes.docx", ".gitignore", "../../etc/passwd", "x"])
def test_only_the_conflicts_own_files_can_be_fetched(
    client: TestClient, lead: Account, conflict: dict, path: str
) -> None:
    base = f"/conflicts/{conflict['conflict_id']}"
    for url, params in (
        (f"{base}/file", {"path": path, "side": "current"}),
        (f"{base}/compare", {"path": path}),
        (f"{base}/pages", {"path": path, "side": "incoming"}),
    ):
        assert client.get(url, params=params, headers=lead.headers).status_code == 404


def test_page_pictures_without_libreoffice_say_how_to_get_them(
    client: TestClient, lead: Account, conflict: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(document_pages, "find_soffice", lambda: None)
    response = client.get(
        f"/conflicts/{conflict['conflict_id']}/pages",
        params={"path": PLAN, "side": "current"},
        headers=lead.headers,
    )
    assert response.status_code == 503
    assert "LibreOffice" in response.json()["detail"]


@pytest.mark.skipif(document_pages.find_soffice() is None, reason="needs LibreOffice")
def test_page_pictures_are_a_pdf_of_the_version(
    client: TestClient, lead: Account, conflict: dict
) -> None:
    response = client.get(
        f"/conflicts/{conflict['conflict_id']}/pages",
        params={"path": PLAN, "side": "incoming"},
        headers=lead.headers,
    )
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"%PDF")


# ------------------------------------------------------------------ deciding


def test_keeping_the_incoming_version(
    client: TestClient,
    db_session: Session,
    lead: Account,
    member: Account,
    copies,
    conflict: dict,
) -> None:
    pia_copy, max_copy = copies
    response = _decide(client, lead, conflict["conflict_id"], "incoming")
    assert response.status_code == 200, response.text

    pia_copy.pull()
    assert _cell(pia_copy.folder / PLAN) == (15, True)
    # The rest of Max's push came along too.
    assert (pia_copy.folder / "Budget" / "notes.docx").exists()
    # Max's own copy just moves forward: his versions are part of the result.
    max_copy.pull()
    assert max_copy.git("rev-parse", "HEAD") == response.json()["head"]

    conflict_row = db_session.get(FileConflict, conflict["conflict_id"])
    db_session.refresh(conflict_row)
    assert conflict_row.status == "resolved"
    assert conflict_row.resolved_by_id == lead.id
    assert conflict_row.result_commit == response.json()["head"]
    assert client.get("/conflicts", headers=lead.headers).json() == []


def test_keeping_the_current_version_keeps_the_rest_of_the_push(
    client: TestClient, lead: Account, copies, conflict: dict
) -> None:
    pia_copy, _max = copies
    assert _decide(client, lead, conflict["conflict_id"], "current").status_code == 200
    pia_copy.pull()
    assert _cell(pia_copy.folder / PLAN) == (12, False)
    assert (pia_copy.folder / "Budget" / "notes.docx").exists()


def test_keeping_both_saves_the_incoming_one_beside_it(
    client: TestClient, lead: Account, copies, conflict: dict
) -> None:
    pia_copy, _max = copies
    response = _decide(client, lead, conflict["conflict_id"], "both")
    assert response.json()["saved_as"] == {PLAN: "Budget/plan (Max's version).xlsx"}
    pia_copy.pull()
    assert _cell(pia_copy.folder / PLAN) == (12, False)
    assert _cell(pia_copy.folder / "Budget" / "plan (Max's version).xlsx") == (15, True)


def test_the_history_keeps_both_versions_after_a_decision(
    client: TestClient, lead: Account, copies, conflict: dict
) -> None:
    pia_copy, _max = copies
    _decide(client, lead, conflict["conflict_id"], "current")
    pia_copy.pull()
    # --full-history: by default git hides a side whose version wasn't kept.
    log = pia_copy.git("log", "--full-history", "--format=%s", "--", PLAN)
    assert "max's numbers" in log and "pia's numbers" in log


def test_a_conflict_is_decided_only_once(client: TestClient, lead: Account, conflict: dict) -> None:
    first = _decide(client, lead, conflict["conflict_id"], "current")
    assert first.status_code == 200
    second = client.post(
        f"/conflicts/{conflict['conflict_id']}/resolve",
        json={"choices": []},
        headers=lead.headers,
    )
    assert second.status_code == 404 or second.status_code == 409


def test_a_decision_on_an_out_of_date_view_is_refused(
    client: TestClient, lead: Account, copies, conflict: dict
) -> None:
    pia_copy, _max = copies
    detail = _detail(client, lead, conflict["conflict_id"])
    # Pia changes the same file again before Lena decides.
    pia_copy.pull()
    pia_copy.write(PLAN, make_xlsx(99))
    pia_copy.commit("pia again")
    pia_copy.push()
    [file] = detail["files"]
    response = client.post(
        f"/conflicts/{conflict['conflict_id']}/resolve",
        json={
            "choices": [
                {
                    "path": PLAN,
                    "keep": "incoming",
                    "current_oid": file["current"]["oid"],
                    "incoming_oid": file["incoming"]["oid"],
                }
            ]
        },
        headers=lead.headers,
    )
    assert response.status_code == 409
    assert "look at it again" in response.json()["detail"]
    # Looking again and deciding works.
    assert _decide(client, lead, conflict["conflict_id"], "incoming").status_code == 200


def test_every_file_needs_a_decision(client: TestClient, lead: Account, conflict: dict) -> None:
    response = client.post(
        f"/conflicts/{conflict['conflict_id']}/resolve",
        json={"choices": []},
        headers=lead.headers,
    )
    assert response.status_code == 422


@pytest.mark.parametrize("keep", ["neither", "", None])
def test_a_nonsense_decision_is_rejected(
    client: TestClient, lead: Account, conflict: dict, keep: object
) -> None:
    response = client.post(
        f"/conflicts/{conflict['conflict_id']}/resolve",
        json={"choices": [{"path": PLAN, "keep": keep}]},
        headers=lead.headers,
    )
    assert response.status_code == 422


def test_a_completed_project_cant_have_conflicts_decided(
    client: TestClient, lead: Account, project: dict, conflict: dict
) -> None:
    client.patch(f"/projects/{project['id']}", json={"status": "completed"}, headers=lead.headers)
    response = _decide(client, lead, conflict["conflict_id"], "current")
    assert response.status_code == 409


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/conflicts"),
        ("get", "/conflicts/1"),
        ("get", "/conflicts/1/compare?path=x"),
        ("get", "/conflicts/1/file?path=x&side=current"),
        ("get", "/conflicts/1/pages?path=x&side=current"),
        ("post", "/conflicts/1/resolve"),
    ],
)
def test_every_conflict_route_requires_login(client: TestClient, method: str, url: str) -> None:
    assert getattr(client, method)(url).status_code == 401


# ---------------------------------------------------------- "keep both" names


@pytest.mark.parametrize(
    ("path", "who", "taken", "expected"),
    [
        ("Budget/plan.xlsx", "Max", set(), "Budget/plan (Max's version).xlsx"),
        ("plan.xlsx", "Max", set(), "plan (Max's version).xlsx"),
        (
            "Budget/plan.xlsx",
            "Max",
            {"budget/plan (max's version).xlsx"},
            "Budget/plan (Max's version 2).xlsx",
        ),
        ("notes", "Ann", set(), "notes (Ann's version)"),
        (".hidden", "Ann", set(), ".hidden (Ann's version)"),
        ("a/b.docx", 'Bad/Name: "x"', set(), "a/b (Bad Name x's version).docx"),
        ("a/b.docx", "///", set(), "a/b (incoming version).docx"),
    ],
)
def test_keep_both_names(path: str, who: str, taken: set, expected: str) -> None:
    assert both_name(path, who, taken) == expected
