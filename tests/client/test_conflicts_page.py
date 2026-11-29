"""Tests for the Conflicts page (2026-11-28): comparing two versions of a file
and choosing which to keep, driven like a user would, in the real app window,
against the live test server, with real pushes made from real copies.
"""

import io
import shutil
import tempfile
from pathlib import Path

import openpyxl
import pytest
from PySide6.QtCore import QRect, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPageSize, QPainter, QPdfWriter
from pytestqt.qtbot import QtBot

from client.files import LocalProjectRepo
from client.views.app_shell import CONFLICTS_ROW, AppShell
from client.views.conflicts_page import ConflictsPage, column_letter
from client.views.document_render import page_html, rows_html, segments_html, summary_text
from client.views.page_compare import changed_regions, pdf_pages
from server.services.document_pages import find_soffice
from shared.roles import ROLE_ADMIN, ROLE_MEMBER
from tests.client.test_projects_screen import (
    WAIT_MS,
    Crew,
    Person,
    _person,
    _theme_manager,
    crew,  # noqa: F401 - the fixture
)
from tests.server.documents import make_docx, make_xlsx

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git installed")


# ------------------------------------------------------- drawing (no server)


def _fmt(**on) -> dict:
    base = {
        "b": False,
        "i": False,
        "u": False,
        "s": False,
        "font": None,
        "size": None,
        "color": None,
        "highlight": None,
    }
    return {**base, **on}


def test_marked_words_are_highlighted_and_formatting_kept() -> None:
    out = segments_html(
        [
            {"text": "The ", "fmt": _fmt(), "mark": None, "note": None},
            {"text": "budget", "fmt": _fmt(b=True), "mark": "fmt", "note": "bold added"},
            {"text": " twelve", "fmt": _fmt(size=14.0), "mark": "ins", "note": None},
            {"text": " ten", "fmt": _fmt(), "mark": "del", "note": None},
        ]
    )
    assert "The " in out
    assert "font-weight:bold;background-color:#ffeb9c;" in out
    assert "font-size:14pt;background-color:#c6efce;" in out
    assert "line-through" in out


def test_document_text_cannot_inject_markup() -> None:
    out = segments_html(
        [
            {
                "text": "<img src=x onerror=alert(1)> & co",
                "fmt": _fmt(font="Arial'; color:red; x:'", color="red;evil", size=10_000),
                "mark": None,
                "note": None,
            }
        ]
    )
    assert "<img" not in out and "&lt;img" in out and "&amp; co" in out
    assert "font-family" not in out and "evil" not in out and "font-size" not in out


def test_both_sides_get_a_block_per_row_and_notes_under_changed_paragraphs() -> None:
    p = {
        "type": "p",
        "heading": 1,
        "align": "center",
        "list": False,
        "segments": [{"text": "Plan", "fmt": _fmt(b=True), "mark": "fmt", "note": "bold added"}],
    }
    rows = [
        {"change": "changed", "a": p, "b": p, "notes": ["style Normal -> Heading 1"]},
        {"change": "added", "a": None, "b": {**p, "heading": 0}, "notes": []},
    ]
    current, incoming = rows_html(rows, "a"), rows_html(rows, "b")
    assert current.count("<h1") == incoming.count("<h1") == 1
    assert "(not in this version)" in current and "(not in this version)" not in incoming
    assert 'Formatting: style Normal -&gt; Heading 1; bold added ("Plan")' in current
    assert "text-align:center" in incoming
    assert page_html("x").startswith('<html><body style="background-color:#ffffff')


def test_the_summary_line_counts_the_changes() -> None:
    document = {"kind": "document", "summary": {"wording": 1, "formatting": 3}}
    assert summary_text(document) == "1 wording change, 3 formatting changes"
    sheet = {"kind": "spreadsheet", "summary": {"cells": 2, "sheets_added": 1}, "truncated": True}
    assert summary_text(sheet).startswith("2 changed cells, 1 new sheet (a very long file")


@pytest.mark.parametrize(("number", "letters"), [(1, "A"), (26, "Z"), (27, "AA"), (703, "AAA")])
def test_column_letters(number: int, letters: str) -> None:
    assert column_letter(number) == letters


def _page(text_at: tuple[int, int] | None = None, color: str = "black") -> QImage:
    image = QImage(400, 500, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    if text_at:
        painter = QPainter(image)
        painter.fillRect(QRect(*text_at, 120, 18), QColor(color))
        painter.end()
    return image


def test_identical_pages_have_no_changed_areas() -> None:
    assert changed_regions(_page((40, 40)), _page((40, 40))) == []


def test_a_moved_line_is_outlined_where_it_was_and_where_it_went() -> None:
    upper, lower = changed_regions(_page((40, 40)), _page((40, 300)))
    assert upper.contains(100, 48) and not upper.contains(100, 308)
    assert lower.contains(100, 308) and not lower.contains(100, 48)


def test_pages_of_different_sizes_are_compared_after_stretching() -> None:
    small = _page((40, 40)).scaled(200, 250)
    assert changed_regions(_page((40, 40)), small) == []


def test_pdf_pages_are_drawn(tmp_path: Path) -> None:
    pdf = tmp_path / "two.pdf"
    writer = QPdfWriter(str(pdf))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    painter = QPainter(writer)
    painter.drawText(200, 200, "Page one")
    writer.newPage()
    painter.drawText(200, 200, "Page two")
    painter.end()
    pages = pdf_pages(str(pdf), width=300)
    assert len(pages) == 2 and pages[0].width() == 300
    assert pdf_pages(str(tmp_path / "missing.pdf")) == []


# ------------------------------------------------ the page, end to end


def _shell(qtbot: QtBot, person: Person) -> AppShell:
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
        settings=QSettings(str(Path(tempfile.mkdtemp()) / "s.ini"), QSettings.Format.IniFormat),
    )
    qtbot.addWidget(shell)
    shell.resize(1300, 850)
    shell.show()
    return shell


def _open(qtbot: QtBot, person: Person) -> ConflictsPage:
    shell = _shell(qtbot, person)
    shell.nav_list.setCurrentRow(CONFLICTS_ROW)
    page = shell.conflicts_page
    page.shell = shell  # type: ignore[attr-defined]
    page.confirm = lambda _t, _q: True
    page.opened = []  # type: ignore[attr-defined]
    page.open_path = page.opened.append  # type: ignore[attr-defined]
    _settle(qtbot, page)
    return page


def _settle(qtbot: QtBot, page: ConflictsPage) -> None:
    vm = page.viewmodel
    qtbot.waitUntil(lambda: vm.loaded and not vm.busy, timeout=WAIT_MS)


def _copy(person: Person, project: dict, folder: Path) -> LocalProjectRepo:
    info = person.client.get_project_files(project["id"])
    repo = LocalProjectRepo(folder)
    repo.create(info["files_id"], person.user["name"], person.user["email"])
    bundle = folder.parent / f"{folder.name}.bundle"
    if person.client.download_project_bundle(project["id"], None, bundle):
        repo.take_bundle(bundle)
    repo.merge_origin()
    return repo


def _push(person: Person, project: dict, repo: LocalProjectRepo) -> dict:
    bundle = repo.folder.parent / f"{repo.folder.name}-push.bundle"
    assert repo.bundle_for_push(bundle)
    result = person.client.push_project_bundle(project["id"], bundle)
    if result["outcome"] == "fast_forward":
        repo.record_pushed(result["head"])
    return result


@pytest.fixture
def conflict(crew: Crew, tmp_path: Path):  # noqa: F811
    """Lena (lead) and Max both change Budget/plan.xlsx and Budget/report.docx;
    Lena pushes first, so Max's push waits."""
    project = crew.lead.client.create_project(crew.team["id"], "Website")
    crew.lead.client.create_task(project["id"], title="Budget")
    lena = _copy(crew.lead, project, tmp_path / "lena")
    max_copy = _copy(crew.member, project, tmp_path / "max")
    for repo, person, value, words, bold in (
        (lena, crew.lead, 12, "The budget is twelve", None),
        (max_copy, crew.member, 15, "The budget is fifteen", "budget"),
    ):
        (repo.folder / "Budget" / "plan.xlsx").write_bytes(make_xlsx(value, bold=bold is not None))
        (repo.folder / "Budget" / "report.docx").write_bytes(make_docx(words, bold=bold))
        repo.save_version(f"{person.user['name']}'s numbers")
    assert _push(crew.lead, project, lena)["outcome"] == "fast_forward"
    result = _push(crew.member, project, max_copy)
    assert result["outcome"] == "conflict"
    return project, lena, max_copy


def _choose_file(qtbot: QtBot, page: ConflictsPage, path: str) -> None:
    for row in range(page.files_list.count()):
        if page.files_list.item(row).data(Qt.ItemDataRole.UserRole) == path:
            page.files_list.setCurrentRow(row)
    qtbot.waitUntil(lambda: path in page.viewmodel.comparisons, timeout=WAIT_MS)


@needs_git
def test_the_lead_sees_the_waiting_push_and_the_menu_counts_it(
    qtbot: QtBot, crew: Crew, conflict  # noqa: F811
) -> None:
    shell = _shell(qtbot, crew.lead)
    qtbot.waitUntil(
        lambda: shell.nav_list.item(CONFLICTS_ROW).text() == "Conflicts (1)", timeout=WAIT_MS
    )
    page = _open(qtbot, crew.lead)
    assert page.waiting_list.count() == 1 and page.mine_list.count() == 0
    assert "Website" in page.waiting_list.item(0).text()
    assert "Max - 2 files" in page.waiting_list.item(0).text()


@needs_git
def test_a_spreadsheets_changed_cells_are_shown_side_by_side(
    qtbot: QtBot, crew: Crew, conflict  # noqa: F811
) -> None:
    page = _open(qtbot, crew.lead)
    page.waiting_list.setCurrentRow(0)
    qtbot.waitUntil(lambda: page.viewmodel.detail is not None, timeout=WAIT_MS)
    assert "Max pushed changes to Website" in page.heading_label.text()
    _choose_file(qtbot, page, "Budget/plan.xlsx")

    assert page.side_stack.currentIndex() == 2  # the spreadsheet grids
    assert page.current_table.item(0, 1).text() == "12"
    incoming = page.incoming_table.item(0, 1)
    assert incoming.text() == "15" and incoming.font().bold()
    assert incoming.toolTip() == "12 -> 15; bold added"
    assert page.cell_changes_list.item(0).text() == "B1: 12 -> 15; bold added"
    assert page.summary_label.text() == "1 changed cell"
    assert "Current version (on the server) - last changed by Lena" in (
        page.sheet_current_header.text()
    )


@needs_git
def test_a_word_documents_changes_are_highlighted_side_by_side(
    qtbot: QtBot, crew: Crew, conflict  # noqa: F811
) -> None:
    page = _open(qtbot, crew.lead)
    page.waiting_list.setCurrentRow(0)
    qtbot.waitUntil(lambda: page.viewmodel.detail is not None, timeout=WAIT_MS)
    _choose_file(qtbot, page, "Budget/report.docx")
    assert page.side_stack.currentIndex() == 1  # the documents
    current, incoming = page.current_text.toPlainText(), page.incoming_text.toPlainText()
    assert "The budget is twelve" in current and "The budget is fifteen" in incoming
    assert 'Formatting: bold added ("budget")' in incoming
    assert "#c6efce" in page.incoming_text.toHtml().lower()  # "fifteen" in green
    assert "wording change" in page.summary_label.text()


@needs_git
def test_keep_both_puts_theirs_beside_it_for_everyone(
    qtbot: QtBot, crew: Crew, conflict, tmp_path: Path  # noqa: F811
) -> None:
    project, _lena, max_copy = conflict
    page = _open(qtbot, crew.lead)
    page.waiting_list.setCurrentRow(0)
    qtbot.waitUntil(lambda: page.viewmodel.detail is not None, timeout=WAIT_MS)
    assert page.keep_incoming_button.text() == "Keep Max's version"
    assert not page.apply_button.isEnabled()

    _choose_file(qtbot, page, "Budget/plan.xlsx")
    page.keep_both_button.click()
    # It moves on to the next file still to decide.
    qtbot.waitUntil(
        lambda: page.files_list.currentItem().data(Qt.ItemDataRole.UserRole)
        == "Budget/report.docx",
        timeout=WAIT_MS,
    )
    page.keep_current_button.click()
    assert page.decided_label.text() == "Decided 2 of 2."
    assert page.apply_button.isEnabled()

    page.apply_button.click()
    _settle(qtbot, page)
    assert "Done" in page.notice_label.text()
    assert "plan (Max's version).xlsx" in page.notice_label.text()
    assert page.waiting_list.count() == 0
    assert page.shell.nav_list.item(CONFLICTS_ROW).text() == "Conflicts"

    # Max pulls: both spreadsheets, Lena's report.
    bundle = tmp_path / "pull.bundle"
    assert crew.member.client.download_project_bundle(project["id"], max_copy.origin(), bundle)
    max_copy.take_bundle(bundle)
    assert max_copy.merge_origin().outcome == "fast_forward"
    folder = max_copy.folder / "Budget"
    book = openpyxl.load_workbook(io.BytesIO((folder / "plan.xlsx").read_bytes()))
    assert book["Budget"]["B1"].value == 12
    theirs = openpyxl.load_workbook(io.BytesIO((folder / "plan (Max's version).xlsx").read_bytes()))
    assert theirs["Budget"]["B1"].value == 15


@needs_git
def test_the_person_who_pushed_sees_it_waiting_but_cannot_choose(
    qtbot: QtBot, crew: Crew, conflict  # noqa: F811
) -> None:
    page = _open(qtbot, crew.member)
    assert page.waiting_list.count() == 0 and page.mine_list.count() == 1
    assert page.shell.nav_list.item(CONFLICTS_ROW).text() == "Conflicts"
    page.mine_list.setCurrentRow(0)
    qtbot.waitUntil(lambda: page.viewmodel.detail is not None, timeout=WAIT_MS)
    assert page.choice_panel.isHidden()
    assert not page.waiting_note.isHidden()
    _choose_file(qtbot, page, "Budget/plan.xlsx")  # comparing is still allowed


@needs_git
def test_each_version_can_be_opened_in_its_own_program(
    qtbot: QtBot, crew: Crew, conflict  # noqa: F811
) -> None:
    page = _open(qtbot, crew.lead)
    page.waiting_list.setCurrentRow(0)
    qtbot.waitUntil(lambda: page.viewmodel.detail is not None, timeout=WAIT_MS)
    _choose_file(qtbot, page, "Budget/report.docx")
    page.open_incoming_button.click()
    qtbot.waitUntil(lambda: bool(page.opened), timeout=WAIT_MS)
    opened = Path(page.opened[0])
    assert opened.name == "report (Max's version).docx"
    assert opened.read_bytes().startswith(b"PK")


@needs_git
def test_another_member_sees_no_conflicts(
    qtbot: QtBot, live_server: str, crew: Crew, conflict  # noqa: F811
) -> None:
    other = _person(live_server, "Pia", ROLE_MEMBER)
    crew.lead.client.add_member(crew.team["id"], other.user["email"])
    page = _open(qtbot, other)
    assert page.waiting_list.count() == page.mine_list.count() == 0
    assert "No conflicts" in page.empty_label.text()


@needs_git
# The app's own search (PATH, then the usual install folders), not PATH alone:
# the Windows installer doesn't add LibreOffice to PATH.
@pytest.mark.skipif(find_soffice() is None, reason="needs LibreOffice")
def test_page_pictures_show_both_versions_with_changes_outlined(
    qtbot: QtBot, crew: Crew, conflict  # noqa: F811
) -> None:
    page = _open(qtbot, crew.lead)
    page.waiting_list.setCurrentRow(0)
    qtbot.waitUntil(lambda: page.viewmodel.detail is not None, timeout=WAIT_MS)
    _choose_file(qtbot, page, "Budget/report.docx")
    page.views.setCurrentWidget(page.page_compare)
    qtbot.waitUntil(lambda: bool(page.page_compare.pages), timeout=120_000)
    number, status, outlined = page.page_compare.pages[0]
    assert (number, status) == (1, "changed") and outlined >= 1


def test_a_conflict_clicked_while_the_list_reloads_still_opens(qtbot: QtBot) -> None:
    """Found in review: the click used to be dropped while a refresh was running."""
    import time
    from types import SimpleNamespace

    from client.viewmodels.conflicts_viewmodel import ConflictsViewModel
    from client.viewmodels.session import Session

    listed = {"id": 7, "can_resolve": True, "submitted_by": {"name": "Max"}}

    def slow_list() -> list[dict]:
        time.sleep(0.3)
        return [listed]

    client = SimpleNamespace(
        base_url="http://127.0.0.1:9",
        list_conflicts=slow_list,
        get_conflict=lambda conflict_id: {**listed, "files": []},
    )
    vm = ConflictsViewModel(Session(client=client, user={"id": 1}))
    vm.refresh()
    assert vm.busy
    vm.select(7)
    qtbot.waitUntil(lambda: vm.detail is not None and not vm.busy, timeout=WAIT_MS)
    assert vm.detail["id"] == 7
