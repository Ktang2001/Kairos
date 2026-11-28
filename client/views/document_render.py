"""Draws a comparison of two document versions the way the documents look (2026-11-28).

The server compares two versions of a file as people see them
(server/services/document_compare) and sends paragraphs, tables and slides
with every word marked: added (``ins``), removed (``del``), or the same words
with different formatting (``fmt``). These functions turn one side of that
into rich text for a ``QTextBrowser``: headings, bold, italics, fonts,
sizes, colours and tables as in the document, with the changes highlighted --
added green, removed red and struck through, formatting yellow, and a short
note under each paragraph saying what formatting changed.

Both sides get a block for every row, with "(not in this version)" where one
side has nothing, so the two stay lined up as they scroll together.

Everything from the file is escaped, and font names, colours and sizes are
checked before they reach the page: a document can't inject markup.
"""

import html
import re

#: The page is drawn like paper, whatever the app's theme: dark text on white.
PAGE_STYLE = "background-color:#ffffff; color:#1f1f1f;"
MARKS = {
    "ins": "background-color:#c6efce;",
    "del": "background-color:#ffc7ce; text-decoration:line-through;",
    "fmt": "background-color:#ffeb9c;",
}
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
_FONT = re.compile(r"[\w .\-]{1,64}")
_NOTE_STYLE = "color:#7a5c00; font-size:8pt; margin-top:0px;"
_MISSING_STYLE = "color:#9a9a9a; font-style:italic;"

CHANGE_WORDS = {"changed": "changed", "added": "added", "removed": "removed", "same": "no changes"}


def _css(fmt: dict) -> str:
    """Inline CSS for a run's formatting (unsafe values dropped)."""
    parts = []
    font = fmt.get("font")
    if isinstance(font, str) and _FONT.fullmatch(font):
        parts.append(f"font-family:'{font}';")
    size = fmt.get("size")
    if isinstance(size, int | float) and 1 <= size <= 200:
        parts.append(f"font-size:{size:g}pt;")
    color = fmt.get("color")
    if isinstance(color, str) and _COLOR.fullmatch(color):
        parts.append(f"color:{color};")
    highlight = fmt.get("highlight")
    if isinstance(highlight, str) and _COLOR.fullmatch(highlight):
        parts.append(f"background-color:{highlight};")
    if fmt.get("b"):
        parts.append("font-weight:bold;")
    if fmt.get("i"):
        parts.append("font-style:italic;")
    lines = [word for key, word in (("u", "underline"), ("s", "line-through")) if fmt.get(key)]
    if lines:
        parts.append(f"text-decoration:{' '.join(lines)};")
    return "".join(parts)


def segments_html(segments: list[dict]) -> str:
    """A paragraph's marked text as rich text."""
    out = []
    for segment in segments:
        text = (
            html.escape(segment["text"], quote=False).replace("\n", "<br>").replace("\t", "&emsp;")
        )
        style = _css(segment.get("fmt") or {})
        mark = MARKS.get(segment.get("mark") or "")
        if mark:
            # A change's highlight wins over the document's own highlight.
            style += mark
            if segment["mark"] == "del" and "underline" in style:
                style += "text-decoration:underline line-through;"
        out.append(f'<span style="{style}">{text}</span>' if style else text)
    return "".join(out) or "&nbsp;"


def format_notes(row: dict) -> list[str]:
    """What formatting changed in a row: paragraph notes, then each word's."""
    notes = list(row.get("notes") or [])
    block = row.get("b") or row.get("a") or {}
    seen = set()
    for segment in block.get("segments") or []:
        if segment.get("mark") == "fmt" and segment.get("note"):
            text = segment["text"].strip()
            note = f'{segment["note"]} ("{text[:40]}{"…" if len(text) > 40 else ""}")'
            if note not in seen:
                seen.add(note)
                notes.append(note)
    return notes


def _paragraph_html(block: dict) -> str:
    style = ""
    align = block.get("align")
    if align in ("left", "center", "right", "justify"):
        style = f' style="text-align:{align};"'
    body = segments_html(block.get("segments") or [])
    if block.get("list"):
        body = "&bull;&nbsp;" + body
    level = block.get("heading") or 0
    if level:
        tag = f"h{min(int(level), 6)}"
        return f"<{tag}{style}>{body}</{tag}>"
    return f"<p{style}>{body}</p>"


def _table_html(block: dict) -> str:
    rows = []
    for row in block.get("rows") or []:
        cells = []
        for cell in row:
            if cell is None:
                cells.append('<td style="background-color:#f0f0f0;">&nbsp;</td>')
            else:
                cells.append(f"<td>{segments_html(cell.get('segments') or [])}</td>")
        rows.append(f"<tr>{''.join(cells)}</tr>")
    return (
        '<table border="1" cellspacing="0" cellpadding="4" '
        f'style="border-color:#bbbbbb;">{"".join(rows)}</table>'
    )


def block_html(block: dict | None) -> str:
    """One paragraph or table, or the "not in this version" placeholder."""
    if block is None:
        return f'<p style="{_MISSING_STYLE}">(not in this version)</p>'
    return _table_html(block) if block.get("type") == "table" else _paragraph_html(block)


def rows_html(rows: list[dict], side: str) -> str:
    """One side ("a": current, "b": incoming) of a document's compared rows."""
    out = []
    for row in rows:
        out.append(block_html(row.get(side)))
        notes = format_notes(row)
        if notes:
            text = "; ".join(html.escape(note, quote=False) for note in notes)
            out.append(f'<p style="{_NOTE_STYLE}">Formatting: {text}</p>')
    return "".join(out)


def slides_html(slides: list[dict], side: str) -> str:
    """One side of a presentation's compared slides, slide by slide."""
    out = []
    for slide in slides:
        number = slide.get("a_number" if side == "a" else "b_number")
        change = CHANGE_WORDS.get(slide.get("change"), slide.get("change") or "")
        title = html.escape(slide.get("title") or "", quote=False)
        if number is None:
            heading = f"(this slide isn't in this version) - {change}"
        else:
            heading = f"Slide {number}{': ' + title if title else ''} - {change}"
        out.append(
            '<p style="background-color:#e8e8e8; font-weight:bold; padding:4px;">' f"{heading}</p>"
        )
        if number is not None:
            out.append(rows_html(slide.get("rows") or [], side))
    return "".join(out)


def page_html(body: str) -> str:
    """A whole page for a ``QTextBrowser``."""
    return f'<html><body style="{PAGE_STYLE}">{body}</body></html>'


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def summary_text(result: dict) -> str:
    """One line saying how much changed, e.g. "4 wording changes, 1 formatting change"."""
    summary = result.get("summary") or {}
    kind = result.get("kind")
    if kind == "spreadsheet":
        parts = [_plural(summary.get("cells", 0), "changed cell")]
        if summary.get("sheets_added"):
            parts.append(_plural(summary["sheets_added"], "new sheet"))
        if summary.get("sheets_removed"):
            parts.append(_plural(summary["sheets_removed"], "removed sheet"))
    else:
        parts = [
            _plural(summary.get("wording", 0), "wording change"),
            _plural(summary.get("formatting", 0), "formatting change"),
        ]
        if summary.get("slides_added"):
            parts.append(_plural(summary["slides_added"], "new slide"))
        if summary.get("slides_removed"):
            parts.append(_plural(summary["slides_removed"], "removed slide"))
    text = ", ".join(parts)
    if result.get("truncated"):
        text += " (a very long file: only the first part is compared; see the page pictures)"
    return text
