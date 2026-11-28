"""Compares two versions of a document as people see them (2026-11-28).

For the Conflicts page: given a file's name and the bytes of its current and
incoming versions, ``compare`` says what kind of file it is and, for the
kinds it can read, every change in wording and formatting -- never the code
inside the file. See ``diff`` for what the result holds.

=============  ==============================================  ===============
kind           files                                           read with
=============  ==============================================  ===============
document       .docx .docm, .odt, .txt .md                     python-docx, odfpy
spreadsheet    .xlsx .xlsm, .ods, .csv                         openpyxl, odfpy
presentation   .pptx, .odp                                     python-pptx, odfpy
image          .png .jpg .jpeg .gif .bmp .webp                 (the app shows both)
other          anything else (.pdf, old .doc/.xls/.ppt, ...)   page pictures only
=============  ==============================================  ===============

Files are untrusted (anyone on the team can push anything), so: nothing over
``limits.MAX_FILE_BYTES`` is read, an Office/OpenDocument file (a zip) that
would unpack to too much is refused before it is opened, reading stops at the
other limits in ``limits`` (``truncated`` says so), and a file that can't be
read gives ``problem`` instead of an error. Nothing here runs macros or
follows links.
"""

import io
import logging
import zipfile
from collections.abc import Callable
from pathlib import PurePosixPath

from server.services.document_compare import diff, odf, sheet, slides, text, word
from server.services.document_compare.limits import (
    MAX_FILE_BYTES,
    MAX_UNPACKED_BYTES,
    MAX_ZIP_ENTRIES,
)

logger = logging.getLogger(__name__)

DOCUMENT, SPREADSHEET, PRESENTATION, IMAGE, OTHER = (
    "document",
    "spreadsheet",
    "presentation",
    "image",
    "other",
)

#: Extension -> (kind, reader). The reader turns bytes into what ``diff`` compares.
_READERS: dict[str, tuple[str, Callable[[bytes], dict]]] = {
    ".docx": (DOCUMENT, word.read_docx),
    ".docm": (DOCUMENT, word.read_docx),
    ".odt": (DOCUMENT, odf.read_odt),
    ".txt": (DOCUMENT, text.read_text),
    ".md": (DOCUMENT, text.read_text),
    ".xlsx": (SPREADSHEET, sheet.read_xlsx),
    ".xlsm": (SPREADSHEET, sheet.read_xlsx),
    ".ods": (SPREADSHEET, odf.read_ods),
    ".csv": (SPREADSHEET, sheet.read_csv),
    ".pptx": (PRESENTATION, slides.read_pptx),
    ".odp": (PRESENTATION, odf.read_odp),
}
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"})
#: Formats that are zip archives inside.
_ZIPPED = frozenset({".docx", ".docm", ".odt", ".xlsx", ".xlsm", ".ods", ".pptx", ".odp"})

UNREADABLE = (
    "Kairos couldn't read this file to compare it. Use the page pictures, or open both "
    "versions to compare them."
)
TOO_BIG = (
    "This file is too big to compare side by side. Use the page pictures, or open both "
    "versions to compare them."
)


def kind_of(filename: str) -> str:
    """What kind of file this is, from its name."""
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix in _READERS:
        return _READERS[suffix][0]
    return IMAGE if suffix in IMAGE_EXTENSIONS else OTHER


def _zip_is_safe(data: bytes) -> bool:
    """True if a zipped document unpacks to a sensible size."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
    except zipfile.BadZipFile:
        return False
    return len(entries) <= MAX_ZIP_ENTRIES and sum(e.file_size for e in entries) <= (
        MAX_UNPACKED_BYTES
    )


def _empty(kind: str) -> dict:
    """A version that doesn't exist (the file was deleted on that side)."""
    if kind == SPREADSHEET:
        return {"sheets": [], "truncated": False}
    if kind == PRESENTATION:
        return {"slides": [], "truncated": False}
    return {"blocks": [], "truncated": False}


def _read(filename: str, data: bytes | None) -> dict:
    """One version, read; raises ValueError (with a message for people) if it can't be."""
    kind, reader = _READERS[PurePosixPath(filename).suffix.lower()]
    if data is None:
        return _empty(kind)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(TOO_BIG)
    if PurePosixPath(filename).suffix.lower() in _ZIPPED and not _zip_is_safe(data):
        raise ValueError(UNREADABLE)
    try:
        return reader(data)
    except Exception as exc:  # noqa: BLE001 - any malformed file: explain, don't crash
        logger.info("Couldn't read %s for comparison: %s: %s", filename, type(exc).__name__, exc)
        raise ValueError(UNREADABLE) from None


def compare(filename: str, current: bytes | None, incoming: bytes | None) -> dict:
    """Compare two versions of ``filename`` (None: that side doesn't have it).

    Always returns ``kind`` and ``summary``; ``problem`` when it couldn't read
    them; and, by kind, ``rows`` (document), ``sheets`` (spreadsheet) or
    ``slides`` (presentation).
    """
    kind = kind_of(filename)
    if kind in (IMAGE, OTHER):
        return {"kind": kind, "summary": {}, "problem": None, "truncated": False}
    try:
        a, b = _read(filename, current), _read(filename, incoming)
    except ValueError as exc:
        return {"kind": kind, "summary": {}, "problem": str(exc), "truncated": False}
    truncated = a["truncated"] or b["truncated"]
    if kind == SPREADSHEET:
        result = diff.diff_sheets(a["sheets"], b["sheets"])
    elif kind == PRESENTATION:
        result = diff.diff_slides(a["slides"], b["slides"])
    else:
        result = diff.diff_blocks(a["blocks"], b["blocks"])
    return {"kind": kind, "problem": None, "truncated": truncated, **result}
