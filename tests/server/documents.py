"""Small real documents for the comparison and conflict tests.

Each builder makes a genuine file of its format with the libraries the server
reads them with, so the tests exercise the real readers on real files.
"""

import io

import docx
import openpyxl
import pptx
from odf.draw import Frame, Page, TextBox
from odf.namespaces import PRESENTATIONNS
from odf.opendocument import (
    OpenDocumentPresentation,
    OpenDocumentSpreadsheet,
    OpenDocumentText,
)
from odf.style import MasterPage, PageLayout, Style, TextProperties
from odf.table import Table, TableCell, TableRow
from odf.text import H, P, Span


def make_docx(sentence: str, *, bold: str | None = None, heading: str = "Report") -> bytes:
    """A Word file: a heading, a sentence (one word optionally bold), and a table."""
    document = docx.Document()
    document.add_heading(heading, 1)
    paragraph = document.add_paragraph()
    words = sentence.split(" ")
    for index, word in enumerate(words):
        run = paragraph.add_run(word + (" " if index < len(words) - 1 else ""))
        run.bold = word == bold
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Total"
    table.cell(0, 1).text = words[-1]
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def make_xlsx(value: float, *, bold: bool = False, fill: str | None = None) -> bytes:
    """An Excel file: a label, a number (optionally bold / filled) and a formula."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Budget"
    sheet["A1"] = "Item"
    sheet["B1"] = value
    sheet["B1"].font = openpyxl.styles.Font(bold=bold)
    if fill:
        sheet["B1"].fill = openpyxl.styles.PatternFill("solid", fgColor=fill)
    sheet["B2"] = "=B1*2"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def make_pptx(title: str, body: str) -> bytes:
    """A PowerPoint file with one title-and-text slide."""
    deck = pptx.Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = title
    slide.placeholders[1].text = body
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def make_odt(word: str, *, bold: bool = False) -> bytes:
    """A LibreOffice text file: a heading, and "The budget is <word>"."""
    document = OpenDocumentText()
    strong = Style(name="B", family="text")
    strong.addElement(TextProperties(fontweight="bold"))
    document.automaticstyles.addElement(strong)
    document.text.addElement(H(outlinelevel=1, text="Report"))
    paragraph = P(text="The ")
    paragraph.addElement(Span(stylename=strong, text="budget") if bold else Span(text="budget"))
    paragraph.addText(f" is {word}")
    document.text.addElement(paragraph)
    out = io.BytesIO()
    document.write(out)
    return out.getvalue()


def make_ods(value: float) -> bytes:
    """A LibreOffice spreadsheet with one number, then a million blank rows
    (as LibreOffice really writes them)."""
    document = OpenDocumentSpreadsheet()
    table = Table(name="Budget")
    row = TableRow()
    cell = TableCell(valuetype="float", value=value)
    cell.addElement(P(text=f"{value:g}"))
    row.addElement(cell)
    table.addElement(row)
    blank = TableRow(numberrowsrepeated=1_048_575)
    blank.addElement(TableCell(numbercolumnsrepeated=1024))
    table.addElement(blank)
    document.spreadsheet.addElement(table)
    out = io.BytesIO()
    document.write(out)
    return out.getvalue()


def make_odp(title: str, body: str) -> bytes:
    """A LibreOffice presentation with one slide."""
    document = OpenDocumentPresentation()
    layout = PageLayout(name="PL")
    document.automaticstyles.addElement(layout)
    master = MasterPage(name="Default", pagelayoutname=layout)
    document.masterstyles.addElement(master)
    page = Page(masterpagename=master)
    for text, is_title in ((title, True), (body, False)):
        frame = Frame(width="20cm", height="3cm", x="1cm", y="1cm")
        if is_title:
            frame.setAttrNS(PRESENTATIONNS, "class", "title")
        box = TextBox()
        box.addElement(P(text=text))
        frame.addElement(box)
        page.addElement(frame)
    document.presentation.addElement(page)
    out = io.BytesIO()
    document.write(out)
    return out.getvalue()
