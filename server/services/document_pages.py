"""Page pictures: a document turned into a PDF by LibreOffice (2026-11-28).

For the Conflicts page's "Page pictures" view, which shows each version's
pages exactly as they print, side by side (the client draws the PDF's pages
and outlines what changed). Optional: it needs LibreOffice on the hosting
computer (``find_soffice``); without it ``LibreOfficeUnavailable`` (503) and
the side-by-side view still works.

Each conversion runs LibreOffice with a brand-new, throwaway profile, so it
works even while the host has LibreOffice open, never touches the host's own
settings, and runs no macros (a fresh profile only allows signed macros from
trusted places, and has none). One conversion runs at a time, each with a
time limit, and LibreOffice's whole process tree is stopped if it runs over.
Results are kept by the file's git id (``.previews/<id>.pdf``): the same
version is converted only once.
"""

import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

#: Seconds one conversion may take.
TIMEOUT_SECONDS = 120

_one_at_a_time = threading.Lock()
_SAFE_SUFFIX = re.compile(r"\.[A-Za-z0-9]{1,8}")


class LibreOfficeUnavailable(Exception):
    """LibreOffice isn't installed on the hosting computer."""


class ConversionFailed(Exception):
    """LibreOffice couldn't turn the file into pages (or took too long)."""


def _windows_places() -> list[Path]:
    places = []
    for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432"):
        root = os.environ.get(variable)
        if root:
            places.append(Path(root) / "LibreOffice" / "program" / "soffice.exe")
    return places


def find_soffice() -> str | None:
    """LibreOffice's program, if it is installed."""
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    if os.name == "nt":
        for place in _windows_places():
            if place.exists():
                return str(place)
    return None


def _stop(process: subprocess.Popen) -> None:
    """Stop LibreOffice and anything it started."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
                timeout=30,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        process.kill()
    process.wait(timeout=30)


def to_pdf(data: bytes, filename: str, cache: Path) -> Path:
    """The pages of ``data`` (a file called ``filename``) as a PDF at ``cache``.

    ``cache`` is reused when it already exists. A PDF is used as it is.
    """
    if cache.exists():
        return cache
    cache.parent.mkdir(parents=True, exist_ok=True)
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        _write_atomically(cache, data)
        return cache
    soffice = find_soffice()
    if soffice is None:
        raise LibreOfficeUnavailable
    # LibreOffice picks how to read a file by its extension.
    suffix = suffix if _SAFE_SUFFIX.fullmatch(suffix) else ""
    with _one_at_a_time, tempfile.TemporaryDirectory(prefix="kairos-pages-") as scratch:
        scratch_path = Path(scratch)
        source = scratch_path / f"version{suffix}"
        source.write_bytes(data)
        out = scratch_path / "out"
        out.mkdir()
        command = [
            soffice,
            f"-env:UserInstallation={(scratch_path / 'profile').as_uri()}",
            "--headless",
            "--norestore",
            "--nologo",
            "--nodefault",
            "--nolockcheck",
            "--convert-to",
            "pdf",
            "--outdir",
            str(out),
            str(source),
        ]
        process = subprocess.Popen(
            command,
            # Never the program's own input: an installed program has none.
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=os.name != "nt",
            # Windows: its own process group (so it can be stopped), no console window.
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            _out, err = process.communicate(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _stop(process)
            raise ConversionFailed(f"took longer than {TIMEOUT_SECONDS}s") from None
        pdf = out / "version.pdf"
        if not pdf.exists():
            logger.info(
                "LibreOffice made no PDF for %s: %s", filename, err.decode(errors="replace")
            )
            raise ConversionFailed("no PDF was made")
        _write_atomically(cache, pdf.read_bytes())
    return cache


def _write_atomically(dest: Path, data: bytes) -> None:
    """Write ``dest`` so a reader never sees half a file."""
    partial = dest.with_suffix(".partial")
    partial.write_bytes(data)
    partial.replace(dest)
