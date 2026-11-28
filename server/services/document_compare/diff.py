"""Compares two read documents the way a person would (2026-11-28).

The readers (``word``, ``odf``, ``sheet``, ``slides``, ``text``) turn a file
into what it *looks like* -- paragraphs of formatted text, tables, cells,
slides -- never its inner code. This module lines the two versions up and
marks what changed, for the Conflicts page to draw side by side:

* **Wording**: words added (``"ins"``, on the incoming side) or removed
  (``"del"``, on the current side), found word by word with ``difflib``.
* **Formatting**: the same words with different formatting (``"fmt"``), with
  a note such as "bold added" or "size 11 -> 14"; and paragraph-level changes
  ("style Normal -> Heading 1", "alignment left -> center").
* **Spreadsheets**: cell by cell -- value, formula and formatting.
* **Presentations**: slide by slide, each compared like a document.

The shapes produced here are plain JSON (lists, dicts, strings), sent to the
client as they are.
"""

import re
from difflib import SequenceMatcher
from typing import Any

#: Words, runs of spaces, and single punctuation marks: the units compared.
_TOKENS = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)

#: Formatting a run can have, as the readers report it, and how to say it.
FORMAT_KEYS = ("b", "i", "u", "s", "font", "size", "color", "highlight")
_ON_OFF = {"b": "bold", "i": "italic", "u": "underline", "s": "strikethrough"}

#: Below this similarity, two paragraphs in the same place are treated as one
#: removed and one added rather than one reworded.
_SAME_PARAGRAPH = 0.3


def plain_format() -> dict[str, Any]:
    """Formatting with nothing set."""
    return {
        "b": False,
        "i": False,
        "u": False,
        "s": False,
        "font": None,
        "size": None,
        "color": None,
        "highlight": None,
    }


def describe_format_change(old: dict[str, Any], new: dict[str, Any]) -> str:
    """Say how formatting changed, e.g. "bold added, size 11 -> 14"."""
    notes = []
    for key in FORMAT_KEYS:
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        if key in _ON_OFF:
            notes.append(f"{_ON_OFF[key]} {'added' if after else 'removed'}")
        elif key == "size":
            notes.append(f"size {_num(before)} -> {_num(after)}")
        elif key == "highlight":
            notes.append(
                "highlight added"
                if not before
                else "highlight removed" if not after else f"highlight {before} -> {after}"
            )
        else:
            label = "colour" if key == "color" else key
            notes.append(f"{label} {before or 'default'} -> {after or 'default'}")
    return ", ".join(notes)


def _num(value: Any) -> str:
    """A size for a note: "11" not "11.0"; "default" when unset."""
    if value is None:
        return "default"
    return f"{value:g}" if isinstance(value, float) else str(value)


# ----------------------------------------------------------------- paragraphs


def _tokens(runs: list[dict]) -> list[tuple[str, dict]]:
    """Split formatted runs into words, spaces and punctuation, each keeping
    its run's formatting."""
    out = []
    for run in runs:
        for match in _TOKENS.finditer(run["text"]):
            out.append((match.group(), run["fmt"]))
    return out


def _segments(tokens: list[tuple[str, dict, str | None, str | None]]) -> list[dict]:
    """Join neighbouring tokens that look the same and are marked the same."""
    segments: list[dict] = []
    for text, fmt, mark, note in tokens:
        if (
            segments
            and segments[-1]["fmt"] == fmt
            and segments[-1]["mark"] == mark
            and (segments[-1]["note"] == note)
        ):
            segments[-1]["text"] += text
        else:
            segments.append({"text": text, "fmt": fmt, "mark": mark, "note": note})
    return segments


def _counted(tokens: list[tuple[str, dict]]) -> int:
    """How many words (not spaces) are in ``tokens``."""
    return sum(1 for text, _ in tokens if text.strip())


def diff_runs(a_runs: list[dict], b_runs: list[dict]) -> tuple[list, list, int, int]:
    """Mark the changes between two paragraphs' runs.

    Returns the current side's segments, the incoming side's, how many words
    were added or removed, and how many kept words changed formatting.
    """
    ta, tb = _tokens(a_runs), _tokens(b_runs)
    matcher = SequenceMatcher(None, [t for t, _ in ta], [t for t, _ in tb], autojunk=False)
    out_a: list[tuple[str, dict, str | None, str | None]] = []
    out_b: list[tuple[str, dict, str | None, str | None]] = []
    wording = formatting = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for (text_a, fmt_a), (text_b, fmt_b) in zip(ta[i1:i2], tb[j1:j2], strict=True):
                if fmt_a != fmt_b and text_a.strip():
                    note = describe_format_change(fmt_a, fmt_b)
                    out_a.append((text_a, fmt_a, "fmt", note))
                    out_b.append((text_b, fmt_b, "fmt", note))
                    formatting += 1
                else:
                    out_a.append((text_a, fmt_a, None, None))
                    out_b.append((text_b, fmt_b, None, None))
            continue
        out_a += [(text, fmt, "del", None) for text, fmt in ta[i1:i2]]
        out_b += [(text, fmt, "ins", None) for text, fmt in tb[j1:j2]]
        wording += _counted(ta[i1:i2]) + _counted(tb[j1:j2])
    return _segments(out_a), _segments(out_b), wording, formatting


def _unchanged(runs: list[dict], mark: str | None = None) -> list[dict]:
    """A whole paragraph's segments, all with the same mark."""
    return _segments([(text, fmt, mark, None) for text, fmt in _tokens(runs)])


_PARAGRAPH_PROPERTIES = (("style", "style"), ("align", "alignment"), ("list", "list"))


def _paragraph_notes(a: dict, b: dict) -> list[str]:
    """Paragraph-level formatting changes ("style Normal -> Heading 1")."""
    notes = []
    for key, label in _PARAGRAPH_PROPERTIES:
        before, after = a.get(key), b.get(key)
        if before == after:
            continue
        if key == "list":
            notes.append("made a list item" if after else "no longer a list item")
        else:
            notes.append(f"{label} {before or 'default'} -> {after or 'default'}")
    return notes


def block_text(block: dict) -> str:
    """A block's words, for lining versions up."""
    if block["type"] == "table":
        return "\n".join(
            "\t".join(" ".join(block_text(p) for p in cell) for cell in row)
            for row in block["rows"]
        )
    return "".join(run["text"] for run in block["runs"])


def _shown(block: dict, segments: list[dict]) -> dict:
    """A paragraph as the client draws it: its look, and its marked text."""
    return {
        "type": "p",
        "heading": block.get("heading", 0),
        "align": block.get("align"),
        "list": block.get("list", False),
        "segments": segments,
    }


def _cell_runs(cell: list[dict]) -> list[dict]:
    """A table cell's paragraphs as one run list (paragraphs on separate lines)."""
    runs: list[dict] = []
    for index, paragraph in enumerate(cell):
        if index:
            runs.append({"text": "\n", "fmt": plain_format()})
        runs += paragraph["runs"]
    return runs


def _table_pair(a: dict | None, b: dict | None, summary: dict) -> tuple[dict | None, dict | None]:
    """Two versions of a table, compared cell by cell in the same position."""
    rows = max(len(a["rows"]) if a else 0, len(b["rows"]) if b else 0)
    out_a: list[list[dict]] = []
    out_b: list[list[dict]] = []
    for r in range(rows):
        row_a = a["rows"][r] if a and r < len(a["rows"]) else None
        row_b = b["rows"][r] if b and r < len(b["rows"]) else None
        cols = max(len(row_a or []), len(row_b or []))
        cells_a, cells_b = [], []
        for c in range(cols):
            cell_a = _cell_runs(row_a[c]) if row_a is not None and c < len(row_a) else None
            cell_b = _cell_runs(row_b[c]) if row_b is not None and c < len(row_b) else None
            if cell_a is not None and cell_b is not None:
                seg_a, seg_b, wording, formatting = diff_runs(cell_a, cell_b)
                summary["wording"] += wording
                summary["formatting"] += formatting
            else:
                seg_a = _unchanged(cell_a, "del") if cell_a is not None else None
                seg_b = _unchanged(cell_b, "ins") if cell_b is not None else None
                summary["wording"] += _counted(_tokens(cell_a or cell_b or []))
            cells_a.append({"segments": seg_a} if seg_a is not None else None)
            cells_b.append({"segments": seg_b} if seg_b is not None else None)
        if row_a is not None:
            out_a.append(cells_a)
        if row_b is not None:
            out_b.append(cells_b)
    return (
        {"type": "table", "rows": out_a} if a else None,
        {"type": "table", "rows": out_b} if b else None,
    )


def _pair(a: dict, b: dict, summary: dict) -> dict:
    """One row of the comparison: the same block in both versions."""
    if a["type"] == "table" and b["type"] == "table":
        shown_a, shown_b = _table_pair(a, b, summary)
        changed = block_text(a) != block_text(b) or shown_a != shown_b
        return {"change": "changed" if changed else "same", "a": shown_a, "b": shown_b, "notes": []}
    seg_a, seg_b, wording, formatting = diff_runs(a["runs"], b["runs"])
    notes = _paragraph_notes(a, b)
    summary["wording"] += wording
    summary["formatting"] += formatting + (1 if notes else 0)
    changed = bool(wording or formatting or notes)
    return {
        "change": "changed" if changed else "same",
        "a": _shown(a, seg_a),
        "b": _shown(b, seg_b),
        "notes": notes,
    }


def _alone(block: dict, side: str, summary: dict) -> dict:
    """A block only one version has: removed (current only) or added (incoming only)."""
    mark = "del" if side == "a" else "ins"
    summary["removed" if side == "a" else "added"] += 1
    if block["type"] == "table":
        shown_a, shown_b = _table_pair(
            block if side == "a" else None, block if side == "b" else None, summary
        )
        shown = shown_a or shown_b
    else:
        summary["wording"] += _counted(_tokens(block["runs"]))
        shown = _shown(block, _unchanged(block["runs"], mark))
    return {
        "change": "removed" if side == "a" else "added",
        "a": shown if side == "a" else None,
        "b": shown if side == "b" else None,
        "notes": [],
    }


def _similar(a: dict, b: dict) -> bool:
    """True if two blocks in the same place are one block reworded."""
    if a["type"] != b["type"]:
        return False
    if a["type"] == "table":
        return True
    ta, tb = block_text(a), block_text(b)
    if not ta.strip() or not tb.strip():
        return ta.strip() == tb.strip()
    return SequenceMatcher(None, ta, tb, autojunk=False).ratio() >= _SAME_PARAGRAPH


def diff_blocks(a_blocks: list[dict], b_blocks: list[dict]) -> dict:
    """Line two documents' paragraphs and tables up, and mark every change."""
    summary = {"wording": 0, "formatting": 0, "added": 0, "removed": 0}
    rows: list[dict] = []
    matcher = SequenceMatcher(
        None, [block_text(x) for x in a_blocks], [block_text(x) for x in b_blocks], autojunk=False
    )
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            rows += [
                _pair(a, b, summary) for a, b in zip(a_blocks[i1:i2], b_blocks[j1:j2], strict=True)
            ]
            continue
        olds, news = a_blocks[i1:i2], b_blocks[j1:j2]
        for k in range(max(len(olds), len(news))):
            a = olds[k] if k < len(olds) else None
            b = news[k] if k < len(news) else None
            if a is not None and b is not None and _similar(a, b):
                rows.append(_pair(a, b, summary))
            else:
                if a is not None:
                    rows.append(_alone(a, "a", summary))
                if b is not None:
                    rows.append(_alone(b, "b", summary))
    return {"rows": rows, "summary": summary}


# --------------------------------------------------------------- spreadsheets


def _cell_format_notes(a: dict, b: dict) -> list[str]:
    """How a cell's formatting changed ("bold added", "fill default -> #FFFF00")."""
    notes = []
    for key in ("b", "i", "u", "s"):
        if a.get(key) != b.get(key):
            notes.append(f"{_ON_OFF[key]} {'added' if b.get(key) else 'removed'}")
    for key, label in (("color", "text colour"), ("fill", "fill"), ("numfmt", "number format")):
        if a.get(key) != b.get(key):
            notes.append(f"{label} {a.get(key) or 'default'} -> {b.get(key) or 'default'}")
    return notes


def _cell_note(a: dict | None, b: dict | None) -> tuple[str, str] | None:
    """How one cell changed -- (kind, note) -- or None if it didn't.

    The kind is the most important change (value, then formula, then
    formatting); the note lists all of them.
    """
    if a is None and b is None:
        return None
    if a is None:
        return "added", f"added: {b['v']}"
    if b is None:
        return "removed", f"removed: {a['v']}"
    kinds, notes = [], []
    if a["v"] != b["v"]:
        kinds.append("value")
        notes.append(f"{a['v'] or '(empty)'} -> {b['v'] or '(empty)'}")
    if a.get("f") != b.get("f"):
        kinds.append("formula")
        notes.append(f"formula {a.get('f') or '(none)'} -> {b.get('f') or '(none)'}")
    format_notes = _cell_format_notes(a["fmt"], b["fmt"])
    if format_notes:
        kinds.append("format")
        notes += format_notes
    return (kinds[0], "; ".join(notes)) if kinds else None


def diff_sheets(a_sheets: list[dict], b_sheets: list[dict]) -> dict:
    """Compare two workbooks sheet by sheet (by name) and cell by cell."""
    summary = {"cells": 0, "sheets_added": 0, "sheets_removed": 0}
    by_name_b = {sheet["name"]: sheet for sheet in b_sheets}
    names = [s["name"] for s in a_sheets] + [
        s["name"] for s in b_sheets if s["name"] not in {x["name"] for x in a_sheets}
    ]
    by_name_a = {sheet["name"]: sheet for sheet in a_sheets}
    sheets = []
    for name in names:
        a, b = by_name_a.get(name), by_name_b.get(name)
        changed: dict[str, dict] = {}
        refs = set((a or {}).get("cells", {})) | set((b or {}).get("cells", {}))
        for ref in refs:
            note = _cell_note(
                (a or {}).get("cells", {}).get(ref), (b or {}).get("cells", {}).get(ref)
            )
            if note:
                changed[ref] = {"kind": note[0], "note": note[1]}
        summary["cells"] += len(changed)
        if a is None:
            summary["sheets_added"] += 1
        if b is None:
            summary["sheets_removed"] += 1
        change = (
            "added" if a is None else "removed" if b is None else ("changed" if changed else "same")
        )
        sheets.append({"name": name, "change": change, "a": a, "b": b, "changed": changed})
    return {"sheets": sheets, "summary": summary}


# --------------------------------------------------------------- presentations


def _slide_text(slide: dict) -> str:
    return slide.get("title", "") + "\n" + "\n".join(block_text(b) for b in slide["blocks"])


def diff_slides(a_slides: list[dict], b_slides: list[dict]) -> dict:
    """Line two presentations' slides up and compare each pair like a document."""
    summary = {
        "wording": 0,
        "formatting": 0,
        "added": 0,
        "removed": 0,
        "slides_added": 0,
        "slides_removed": 0,
    }
    slides = []

    def add(a_index: int | None, b_index: int | None) -> None:
        a = a_slides[a_index] if a_index is not None else None
        b = b_slides[b_index] if b_index is not None else None
        result = diff_blocks(a["blocks"] if a else [], b["blocks"] if b else [])
        for key in ("wording", "formatting"):
            summary[key] += result["summary"][key]
        if a is None:
            summary["slides_added"] += 1
        if b is None:
            summary["slides_removed"] += 1
        changed = any(row["change"] != "same" for row in result["rows"])
        slides.append(
            {
                "change": (
                    "added"
                    if a is None
                    else "removed" if b is None else ("changed" if changed else "same")
                ),
                "a_number": a_index + 1 if a_index is not None else None,
                "b_number": b_index + 1 if b_index is not None else None,
                "title": (b or a or {}).get("title", ""),
                "rows": result["rows"],
            }
        )

    matcher = SequenceMatcher(
        None,
        [_slide_text(s) for s in a_slides],
        [_slide_text(s) for s in b_slides],
        autojunk=False,
    )
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                add(i1 + k, j1 + k)
            continue
        for k in range(max(i2 - i1, j2 - j1)):
            a_index = i1 + k if i1 + k < i2 else None
            b_index = j1 + k if j1 + k < j2 else None
            add(a_index, b_index)
    return {"slides": slides, "summary": summary}
