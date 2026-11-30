"""Reads OpenDocument files -- LibreOffice's .odt, .ods and .odp -- as they look.

Uses odfpy. An OpenDocument file keeps formatting in named styles (a run of
text says "style T3", and T3 says "bold, 14pt", maybe on top of a parent
style). ``_Styles`` follows those names so each run gets the formatting a
person would see.
"""

import io
from typing import Any

from odf.draw import Frame
from odf.namespaces import DRAWNS, FONS, PRESENTATIONNS, STYLENS, TABLENS, TEXTNS
from odf.opendocument import load
from openpyxl.utils import get_column_letter

from server.services.document_compare.diff import plain_format
from server.services.document_compare.limits import (
    MAX_BLOCKS,
    MAX_COLUMNS,
    MAX_ROWS,
    MAX_SHEETS,
    MAX_SLIDES,
)
from server.services.document_compare.sheet import plain_cell

_TEXT_NODE = 3
_BOLD = frozenset({"bold", "600", "700", "800", "900"})
_ALIGN = {
    "start": "left",
    "left": "left",
    "center": "center",
    "end": "right",
    "right": "right",
    "justify": "justify",
}
#: Containers whose paragraphs count as the document's own text.
_SECTIONS = frozenset(
    {
        (TEXTNS, "section"),
        (TEXTNS, "index-body"),
        (TEXTNS, "table-of-content"),
        (TEXTNS, "alphabetical-index"),
        (TEXTNS, "illustration-index"),
    }
)
#: Inside a paragraph: containers whose text is part of the line.
_INLINE = frozenset({(TEXTNS, "a"), (TEXTNS, "meta"), (TEXTNS, "ruby"), (TEXTNS, "ruby-base")})


def _qname(node: Any) -> tuple[str, str] | None:
    return getattr(node, "qname", None)


def _attr(node: Any, ns: str, name: str) -> str | None:
    return node.attributes.get((ns, name)) if hasattr(node, "attributes") else None


class _Styles:
    """Every named style in the file, with their parents followed."""

    def __init__(self, document: Any) -> None:
        self._styles: dict[str, Any] = {}
        self._automatic: set[str] = set()
        for container, automatic in ((document.styles, False), (document.automaticstyles, True)):
            for style in container.childNodes:
                if _qname(style) == (STYLENS, "style"):
                    name = _attr(style, STYLENS, "name")
                    if name:
                        self._styles[name] = style
                        if automatic:
                            self._automatic.add(name)

    def _chain(self, name: str | None) -> list[Any]:
        chain = []
        while name and name in self._styles and len(chain) < 20:
            style = self._styles[name]
            chain.append(style)
            name = _attr(style, STYLENS, "parent-style-name")
        return chain

    def props(self, name: str | None, kind: str) -> dict:
        """The merged ``<kind>-properties`` of a style and its parents (nearest wins)."""
        merged: dict = {}
        for style in reversed(self._chain(name)):
            for child in style.childNodes:
                if _qname(child) == (STYLENS, kind):
                    merged.update(child.attributes)
        return merged

    def display_name(self, name: str | None) -> str:
        """The style's name as LibreOffice shows it ("Heading 1", "Default Paragraph Style")."""
        for style in self._chain(name):
            style_name = _attr(style, STYLENS, "name")
            if style_name in self._automatic:
                continue
            shown = _attr(style, STYLENS, "display-name") or style_name or ""
            return shown.replace("_20_", " ")
        return "Default"


def _format(props: dict) -> dict:
    """OpenDocument text properties as a run's formatting."""
    fmt = plain_format()
    fmt["b"] = props.get((FONS, "font-weight")) in _BOLD
    fmt["i"] = props.get((FONS, "font-style")) in ("italic", "oblique")
    fmt["u"] = props.get((STYLENS, "text-underline-style"), "none") != "none"
    fmt["s"] = props.get((STYLENS, "text-line-through-style"), "none") != "none"
    fmt["font"] = props.get((STYLENS, "font-name"))
    size = props.get((FONS, "font-size"), "")
    fmt["size"] = float(size[:-2]) if size.endswith("pt") and _is_number(size[:-2]) else None
    color = props.get((FONS, "color"))
    fmt["color"] = color.upper() if color else None
    highlight = props.get((FONS, "background-color"))
    fmt["highlight"] = highlight.upper() if highlight and highlight != "transparent" else None
    return fmt


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def _runs(node: Any, styles: _Styles, props: dict, out: list[dict]) -> None:
    """The formatted text inside a paragraph (or a span inside it)."""
    for child in node.childNodes:
        if child.nodeType == _TEXT_NODE:
            out.append({"text": child.data, "fmt": _format(props)})
            continue
        name = _qname(child)
        if name == (TEXTNS, "span"):
            inner = {**props, **styles.props(_attr(child, TEXTNS, "style-name"), "text-properties")}
            _runs(child, styles, inner, out)
        elif name == (TEXTNS, "s"):
            count = _attr(child, TEXTNS, "c") or "1"
            out.append(
                {
                    "text": " " * min(int(count) if count.isdigit() else 1, 100),
                    "fmt": _format(props),
                }
            )
        elif name == (TEXTNS, "tab"):
            out.append({"text": "\t", "fmt": _format(props)})
        elif name == (TEXTNS, "line-break"):
            out.append({"text": "\n", "fmt": _format(props)})
        elif name in _INLINE:
            _runs(child, styles, props, out)


def _paragraph(node: Any, styles: _Styles, in_list: bool, heading: int | None = None) -> dict:
    style_name = _attr(node, TEXTNS, "style-name")
    runs: list[dict] = []
    _runs(node, styles, styles.props(style_name, "text-properties"), runs)
    if heading is None:
        level = _attr(node, TEXTNS, "outline-level") or "1"
        heading = (int(level) if level.isdigit() else 1) if _qname(node) == (TEXTNS, "h") else 0
    align = styles.props(style_name, "paragraph-properties").get((FONS, "text-align"))
    return {
        "type": "p",
        "style": styles.display_name(style_name),
        "heading": heading,
        "align": _ALIGN.get(align) if align else None,
        "list": in_list,
        "runs": runs,
    }


def _table(node: Any, styles: _Styles) -> dict:
    rows = []
    for row in _rows(node):
        cells = []
        for cell in row.childNodes:
            if _qname(cell) in ((TABLENS, "table-cell"), (TABLENS, "covered-table-cell")):
                paragraphs: list[dict] = []
                _blocks(cell, styles, paragraphs, in_list=False)
                cells.append([p for p in paragraphs if p["type"] == "p"])
        rows.append(cells)
    return {"type": "table", "rows": rows}


def _rows(table: Any) -> list[Any]:
    """A table's rows, including those inside header and row groups."""
    found = []
    for child in table.childNodes:
        name = _qname(child)
        if name == (TABLENS, "table-row"):
            found.append(child)
        elif name in (
            (TABLENS, "table-header-rows"),
            (TABLENS, "table-rows"),
            (TABLENS, "table-row-group"),
        ):
            found += _rows(child)
    return found


def _blocks(container: Any, styles: _Styles, out: list[dict], in_list: bool) -> None:
    """The paragraphs, list items and tables in ``container``, in reading order."""
    for child in container.childNodes:
        if len(out) >= MAX_BLOCKS:
            return
        name = _qname(child)
        if name in ((TEXTNS, "p"), (TEXTNS, "h")):
            out.append(_paragraph(child, styles, in_list))
        elif name == (TEXTNS, "list"):
            for item in child.childNodes:
                if _qname(item) in ((TEXTNS, "list-item"), (TEXTNS, "list-header")):
                    _blocks(item, styles, out, in_list=True)
        elif name == (TABLENS, "table"):
            out.append(_table(child, styles))
        elif name in _SECTIONS:
            _blocks(child, styles, out, in_list)


def _open(data: bytes) -> Any:
    return load(io.BytesIO(data))


# ---------------------------------------------------------------- the formats


def read_odt(data: bytes) -> dict:
    """A text document's paragraphs and tables, in order."""
    document = _open(data)
    styles = _Styles(document)
    blocks: list[dict] = []
    _blocks(document.text, styles, blocks, in_list=False)
    return {"blocks": blocks, "truncated": len(blocks) >= MAX_BLOCKS}


def _cell_text(cell: Any, styles: _Styles) -> str:
    paragraphs: list[dict] = []
    _blocks(cell, styles, paragraphs, in_list=False)
    return "\n".join("".join(r["text"] for r in p["runs"]) for p in paragraphs if p["type"] == "p")


def _cell_format(cell: Any, styles: _Styles) -> dict:
    style_name = _attr(cell, TABLENS, "style-name")
    text = _format(styles.props(style_name, "text-properties"))
    fill = styles.props(style_name, "table-cell-properties").get((FONS, "background-color"))
    return {
        "b": text["b"],
        "i": text["i"],
        "u": text["u"],
        "s": text["s"],
        "color": None if text["color"] in (None, "#000000") else text["color"],
        "fill": fill.upper() if fill and fill != "transparent" else None,
        "numfmt": None,
    }


def read_ods(data: bytes) -> dict:
    """Each sheet's non-empty cells, by reference ("B3")."""
    document = _open(data)
    styles = _Styles(document)
    sheets = []
    truncated = False
    tables = [t for t in document.spreadsheet.childNodes if _qname(t) == (TABLENS, "table")]
    truncated = len(tables) > MAX_SHEETS
    for table in tables[:MAX_SHEETS]:
        cells: dict[str, dict] = {}
        r = max_col = 0
        for row in _rows(table):
            repeat = int(_attr(row, TABLENS, "number-rows-repeated") or 1)
            contents = []
            for cell in row.childNodes:
                if _qname(cell) not in ((TABLENS, "table-cell"), (TABLENS, "covered-table-cell")):
                    continue
                columns = int(_attr(cell, TABLENS, "number-columns-repeated") or 1)
                formula = _attr(cell, TABLENS, "formula")
                if formula and formula.startswith("of:"):
                    formula = formula[3:]
                fmt = _cell_format(cell, styles)
                contents.append((columns, _cell_text(cell, styles), formula, fmt))
            if not any(text or formula for _, text, formula, _f in contents):
                r += repeat  # blank rows (often repeated a million times): skip
                continue
            for _ in range(min(repeat, MAX_ROWS - r)):
                r += 1
                c = 0
                for columns, text, formula, fmt in contents:
                    for _ in range(min(columns, MAX_COLUMNS - c)):
                        c += 1
                        if text or formula:
                            cell_out = plain_cell(text)
                            cell_out["f"] = formula
                            cell_out["fmt"] = fmt
                            cells[f"{get_column_letter(c)}{r}"] = cell_out
                            max_col = max(max_col, c)
            if r >= MAX_ROWS:
                truncated = True
                break
        name = _attr(table, TABLENS, "name") or f"Sheet{len(sheets) + 1}"
        sheets.append(
            {"name": name, "cells": cells, "max_row": min(r, MAX_ROWS), "max_col": max_col}
        )
    return {"sheets": sheets, "truncated": truncated}


def _in_notes(node: Any) -> bool:
    """True for a frame on a slide's speaker-notes page, not the slide itself."""
    parent = getattr(node, "parentNode", None)
    while parent is not None:
        if _qname(parent) == (PRESENTATIONNS, "notes"):
            return True
        parent = getattr(parent, "parentNode", None)
    return False


def read_odp(data: bytes) -> dict:
    """The slides, each with its title and blocks of text."""
    document = _open(data)
    styles = _Styles(document)
    pages = [p for p in document.presentation.childNodes if _qname(p) == (DRAWNS, "page")]
    slides = []
    for page in pages[:MAX_SLIDES]:
        title, blocks = "", []
        for frame in page.getElementsByType(Frame):
            if _in_notes(frame):
                continue
            is_title = _attr(frame, PRESENTATIONNS, "class") == "title"
            for child in frame.childNodes:
                if _qname(child) == (DRAWNS, "text-box"):
                    found: list[dict] = []
                    _blocks(child, styles, found, in_list=False)
                    if is_title:
                        for block in found:
                            block["heading"] = 1
                        title = " ".join(
                            "".join(r["text"] for r in b["runs"]) for b in found if b["type"] == "p"
                        )
                    blocks += found
                elif _qname(child) == (TABLENS, "table"):
                    blocks.append(_table(child, styles))
        slides.append({"title": title, "blocks": blocks[:MAX_BLOCKS]})
    return {"slides": slides, "truncated": len(pages) > MAX_SLIDES}
