"""Reads an Excel workbook (.xlsx) or a CSV file into cells, as they look.

Cells show their *values* -- what Excel last calculated and saved, the same
thing a person sees in the grid -- with any formula kept alongside for the
comparison's notes. Uses openpyxl (which uses defusedxml when installed).
"""

import csv
import io
from datetime import date, datetime, time
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from server.services.document_compare.limits import MAX_COLUMNS, MAX_ROWS, MAX_SHEETS


def show_value(value: Any, number_format: str | None = None) -> str:
    """A cell's value as text, close to how a spreadsheet shows it."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="minutes").removesuffix(" 00:00")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (int, float)):
        if number_format and "%" in number_format:
            return f"{value * 100:.10g}%"
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return f"{value:.10g}"
    return str(value)


def _color(color: Any) -> str | None:
    """An openpyxl colour as "#RRGGBB" (theme and indexed colours: None)."""
    rgb = getattr(color, "rgb", None)
    if isinstance(rgb, str) and len(rgb) in (6, 8):
        return f"#{rgb[-6:].upper()}"
    return None


def _cell_format(cell: Any) -> dict:
    font, fill = cell.font, cell.fill
    solid = fill is not None and fill.fill_type == "solid"
    number_format = cell.number_format if cell.number_format != "General" else None
    color = _color(font.color) if font is not None else None
    return {
        "b": bool(font.b) if font is not None else False,
        "i": bool(font.i) if font is not None else False,
        "u": bool(font.u) if font is not None else False,
        "s": bool(font.strike) if font is not None else False,
        # Black text is the default: not worth a note when one side spells it out.
        "color": None if color == "#000000" else color,
        "fill": _color(fill.fgColor) if solid else None,
        "numfmt": number_format,
    }


def read_xlsx(data: bytes) -> dict:
    """Each sheet's non-empty cells (by reference, e.g. "B3")."""
    values = load_workbook(io.BytesIO(data), data_only=True)
    formulas = load_workbook(io.BytesIO(data), data_only=False)
    sheets = []
    truncated = len(values.worksheets) > MAX_SHEETS
    for sheet in values.worksheets[:MAX_SHEETS]:
        formula_sheet = formulas[sheet.title]
        rows = min(sheet.max_row, MAX_ROWS)
        cols = min(sheet.max_column, MAX_COLUMNS)
        truncated = truncated or sheet.max_row > MAX_ROWS or sheet.max_column > MAX_COLUMNS
        cells: dict[str, dict] = {}
        for row in sheet.iter_rows(min_row=1, max_row=rows, max_col=cols):
            for cell in row:
                raw = formula_sheet[cell.coordinate].value
                formula = raw if isinstance(raw, str) and raw.startswith("=") else None
                fmt = _cell_format(cell)
                shown = show_value(cell.value, cell.number_format)
                if not shown and formula is None and not any(fmt.values()):
                    continue
                cells[cell.coordinate] = {"v": shown, "f": formula, "fmt": fmt}
        sheets.append({"name": sheet.title, "cells": cells, "max_row": rows, "max_col": cols})
    return {"sheets": sheets, "truncated": truncated}


def plain_cell(text: str) -> dict:
    """A cell with no formatting (CSV, or a reader that can't tell)."""
    return {
        "v": text,
        "f": None,
        "fmt": {
            "b": False,
            "i": False,
            "u": False,
            "s": False,
            "color": None,
            "fill": None,
            "numfmt": None,
        },
    }


def read_csv(data: bytes) -> dict:
    """A CSV file as one sheet."""
    text = data.decode("utf-8-sig", errors="replace")
    cells: dict[str, dict] = {}
    max_row = max_col = 0
    truncated = False
    for r, row in enumerate(csv.reader(io.StringIO(text)), start=1):
        if r > MAX_ROWS:
            truncated = True
            break
        for c, value in enumerate(row[:MAX_COLUMNS], start=1):
            if value:
                cells[f"{get_column_letter(c)}{r}"] = plain_cell(value)
                max_col = max(max_col, c)
        truncated = truncated or len(row) > MAX_COLUMNS
        max_row = r
    sheet = {"name": "Sheet1", "cells": cells, "max_row": max_row, "max_col": max_col}
    return {"sheets": [sheet], "truncated": truncated}
