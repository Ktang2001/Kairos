"""Tests for comparing two versions of a document as people see them (2026-11-28)."""

import io
import zipfile

import pytest

from server.services.document_compare import compare, kind_of
from server.services.document_compare.diff import describe_format_change, plain_format
from server.services.document_compare.limits import MAX_FILE_BYTES
from tests.server.documents import (
    make_docx,
    make_odp,
    make_ods,
    make_odt,
    make_pptx,
    make_xlsx,
)


def _marked(segments: list[dict]) -> list[tuple]:
    return [(s["text"], s["mark"], s["note"]) for s in segments if s["mark"]]


def _paragraph_rows(result: dict) -> list[dict]:
    return [r for r in result["rows"] if (r["a"] or r["b"])["type"] == "p"]


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Report.DOCX", "document"),
        ("notes.odt", "document"),
        ("readme.md", "document"),
        ("Budget.xlsx", "spreadsheet"),
        ("Budget.ods", "spreadsheet"),
        ("data.csv", "spreadsheet"),
        ("Deck.pptx", "presentation"),
        ("Deck.odp", "presentation"),
        ("photo.JPG", "image"),
        ("old.doc", "other"),
        ("scan.pdf", "other"),
        ("no-extension", "other"),
    ],
)
def test_files_are_recognised_by_their_extension(name: str, kind: str) -> None:
    assert kind_of(name) == kind


def test_word_wording_and_formatting_changes_are_found() -> None:
    result = compare(
        "Report.docx",
        make_docx("The budget is ten"),
        make_docx("The budget is twelve", bold="budget"),
    )
    assert result["kind"] == "document" and result["problem"] is None
    assert result["summary"]["formatting"] == 1
    _heading, sentence = _paragraph_rows(result)
    assert sentence["change"] == "changed"
    assert _marked(sentence["a"]["segments"]) == [
        ("budget", "fmt", "bold added"),
        ("ten", "del", None),
    ]
    assert _marked(sentence["b"]["segments"]) == [
        ("budget", "fmt", "bold added"),
        ("twelve", "ins", None),
    ]
    # The table's changed cell is marked too.
    [table] = [r for r in result["rows"] if r["b"] and r["b"]["type"] == "table"]
    assert table["change"] == "changed"
    assert _marked(table["b"]["rows"][0][1]["segments"]) == [("twelve", "ins", None)]


def test_an_unchanged_document_shows_no_changes() -> None:
    same = make_docx("Nothing new here")
    result = compare("Report.docx", same, same)
    assert all(row["change"] == "same" for row in result["rows"])
    assert result["summary"] == {"wording": 0, "formatting": 0, "added": 0, "removed": 0}


def test_a_heading_style_change_is_a_formatting_change() -> None:
    a = make_docx("Body", heading="Plan")
    import docx

    document = docx.Document(io.BytesIO(a))
    document.paragraphs[0].style = document.styles["Heading 2"]
    out = io.BytesIO()
    document.save(out)
    result = compare("Report.docx", a, out.getvalue())
    heading = _paragraph_rows(result)[0]
    assert heading["notes"] == ["style Heading 1 -> Heading 2"]


def test_a_deleted_document_shows_everything_removed() -> None:
    result = compare("Report.docx", make_docx("Gone soon"), None)
    assert {row["change"] for row in result["rows"]} == {"removed"}
    assert result["summary"]["removed"] == len(result["rows"])


def test_excel_cells_are_compared_by_value_and_formatting() -> None:
    result = compare("Budget.xlsx", make_xlsx(10), make_xlsx(12, bold=True, fill="FFFF00"))
    assert result["kind"] == "spreadsheet"
    [sheet] = result["sheets"]
    assert sheet["name"] == "Budget" and sheet["change"] == "changed"
    assert sheet["changed"] == {
        "B1": {
            "kind": "value",
            "note": "10 -> 12; bold added; fill default -> #FFFF00",
        }
    }
    assert sheet["a"]["cells"]["B2"]["f"] == "=B1*2"


def test_a_formatting_only_cell_change_is_found() -> None:
    result = compare("Budget.xlsx", make_xlsx(10), make_xlsx(10, bold=True))
    assert result["sheets"][0]["changed"] == {"B1": {"kind": "format", "note": "bold added"}}


def test_powerpoint_slides_are_compared_by_their_text() -> None:
    result = compare(
        "Deck.pptx", make_pptx("Plan", "We ship in May"), make_pptx("Plan", "We ship in June")
    )
    [slide] = result["slides"]
    assert (slide["change"], slide["title"], slide["a_number"], slide["b_number"]) == (
        "changed",
        "Plan",
        1,
        1,
    )
    body = next(r for r in slide["rows"] if r["change"] == "changed")
    assert _marked(body["b"]["segments"]) == [("June", "ins", None)]


def test_libreoffice_text_documents_are_compared() -> None:
    result = compare("Report.odt", make_odt("ten"), make_odt("twelve", bold=True))
    assert result["problem"] is None
    heading, sentence = _paragraph_rows(result)
    assert heading["a"]["heading"] == 1 and heading["change"] == "same"
    assert _marked(sentence["b"]["segments"]) == [
        ("budget", "fmt", "bold added"),
        ("twelve", "ins", None),
    ]


def test_libreoffice_spreadsheets_are_compared_quickly_despite_blank_rows() -> None:
    result = compare("Budget.ods", make_ods(10), make_ods(12))
    assert result["sheets"][0]["changed"] == {"A1": {"kind": "value", "note": "10 -> 12"}}


def test_libreoffice_presentations_are_compared() -> None:
    result = compare("Deck.odp", make_odp("Plan", "Ship in May"), make_odp("Plan", "Ship in June"))
    [slide] = result["slides"]
    assert (slide["change"], slide["title"]) == ("changed", "Plan")
    assert result["summary"]["wording"] == 2


def test_csv_and_text_files_are_compared() -> None:
    csv = compare("data.csv", b"name,amount\nrent,100\n", b"name,amount\nrent,120\n")
    assert csv["sheets"][0]["changed"] == {"B2": {"kind": "value", "note": "100 -> 120"}}
    text = compare("notes.txt", b"one\ntwo\n", b"one\nthree\n")
    assert [row["change"] for row in text["rows"]] == ["same", "removed", "added"]


@pytest.mark.parametrize("name", ["Report.docx", "Budget.xlsx", "Deck.pptx", "Report.odt"])
def test_a_file_that_isnt_what_it_says_is_explained_not_crashed_on(name: str) -> None:
    result = compare(name, b"this is not a document", b"nor is this")
    assert "couldn't read" in result["problem"]


def test_a_zip_bomb_is_refused_before_it_is_opened() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"\0" * (400 * 1024 * 1024))
    result = compare("Report.docx", out.getvalue(), make_docx("fine"))
    assert "couldn't read" in result["problem"]


def test_a_huge_file_is_not_compared() -> None:
    result = compare("notes.txt", b"x" * (MAX_FILE_BYTES + 1), b"y")
    assert "too big" in result["problem"]


def test_images_and_other_files_are_left_to_the_pictures() -> None:
    assert compare("photo.png", b"a", b"b")["kind"] == "image"
    assert compare("old.doc", b"a", b"b") == {
        "kind": "other",
        "summary": {},
        "problem": None,
        "truncated": False,
    }


def test_formatting_changes_are_described_in_words() -> None:
    old = plain_format()
    new = {**old, "b": True, "i": True, "size": 14.0, "color": "#FF0000", "highlight": "#FFFF00"}
    old["size"] = 11.0
    assert describe_format_change(old, new) == (
        "bold added, italic added, size 11 -> 14, colour default -> #FF0000, highlight added"
    )
