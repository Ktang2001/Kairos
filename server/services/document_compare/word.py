"""Reads a Word document (.docx) into paragraphs and tables, as it looks.

Uses python-docx. Formatting a run doesn't set itself comes from its
paragraph's style (and that style's parents), the way Word shows it.
"""

import io
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from server.services.document_compare.diff import plain_format
from server.services.document_compare.limits import MAX_BLOCKS

#: Word's highlight colours, as the colours the Conflicts page paints.
_HIGHLIGHTS = {
    "YELLOW": "#FFFF00",
    "BRIGHT_GREEN": "#00FF00",
    "TURQUOISE": "#00FFFF",
    "PINK": "#FF00FF",
    "BLUE": "#0000FF",
    "RED": "#FF0000",
    "DARK_BLUE": "#000080",
    "TEAL": "#008080",
    "GREEN": "#008000",
    "VIOLET": "#800080",
    "DARK_RED": "#800000",
    "DARK_YELLOW": "#808000",
    "GRAY_50": "#808080",
    "GRAY_25": "#C0C0C0",
    "BLACK": "#000000",
    "WHITE": "#FFFFFF",
}


def _from_style(style: Any, attr: str) -> Any:
    """``attr`` of the style's font, or of the first parent style that sets it."""
    seen = 0
    while style is not None and seen < 20:  # styles can't really loop; just in case
        value = getattr(style.font, attr, None)
        if value is not None:
            return value
        style = style.base_style
        seen += 1
    return None


def _run(run: Run, style: Any) -> dict:
    """One stretch of text with its formatting."""
    font = run.font

    def pick(attr: str) -> Any:
        value = getattr(font, attr, None)
        return value if value is not None else _from_style(style, attr)

    fmt = plain_format()
    fmt["b"] = bool(pick("bold"))
    fmt["i"] = bool(pick("italic"))
    fmt["u"] = bool(pick("underline"))
    fmt["s"] = bool(pick("strike"))
    fmt["font"] = pick("name")
    size = pick("size")
    fmt["size"] = float(size.pt) if size is not None else None
    try:
        rgb = font.color.rgb if font.color is not None and font.color.type is not None else None
    except (AttributeError, ValueError):  # theme colours have no fixed RGB
        rgb = None
    fmt["color"] = f"#{rgb}" if rgb is not None else None
    highlight = font.highlight_color
    fmt["highlight"] = _HIGHLIGHTS.get(highlight.name) if highlight is not None else None
    return {"text": run.text, "fmt": fmt}


def _heading_level(style_name: str) -> int:
    """1-9 for Word's heading styles (and 1 for Title), 0 for body text."""
    if style_name == "Title":
        return 1
    if style_name.startswith("Heading "):
        level = style_name.removeprefix("Heading ").strip()
        if level.isdigit():
            return int(level)
    return 0


def _paragraph(paragraph: Paragraph) -> dict:
    style = paragraph.style
    style_name = style.name if style is not None else "Normal"
    alignment = paragraph.alignment
    if alignment is None and style is not None:
        alignment = style.paragraph_format.alignment
    p_pr = paragraph._p.pPr
    runs = []
    for item in paragraph.iter_inner_content():
        for run in item.runs if hasattr(item, "runs") else [item]:
            runs.append(_run(run, style))
    return {
        "type": "p",
        "style": style_name,
        "heading": _heading_level(style_name),
        "align": alignment.name.lower() if alignment is not None else None,
        "list": (p_pr is not None and p_pr.numPr is not None) or "List" in style_name,
        "runs": runs,
    }


def _table(table: Table) -> dict:
    rows = []
    for row in table.rows:
        rows.append([[_paragraph(p) for p in cell.paragraphs] for cell in row.cells])
    return {"type": "table", "rows": rows}


def read_docx(data: bytes) -> dict:
    """The document's paragraphs and tables, in order."""
    document = Document(io.BytesIO(data))
    blocks = []
    truncated = False
    for child in document.element.body.iterchildren():
        if len(blocks) >= MAX_BLOCKS:
            truncated = True
            break
        if child.tag == qn("w:p"):
            blocks.append(_paragraph(Paragraph(child, document)))
        elif child.tag == qn("w:tbl"):
            blocks.append(_table(Table(child, document)))
    return {"blocks": blocks, "truncated": truncated}
