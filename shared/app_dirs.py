"""Where the installed apps keep their own files (2026-11-28, first release).

Run from the source code, Kairos keeps everything where it always has
(the server under ``server/db/``). Run as an installed program -- built by
PyInstaller, see release/ -- the program's own folder may be read-only
(Program Files) or temporary, so each app keeps its files in the person's
own data folder instead:

=========  =====================================  ==================================
           Windows                                Linux
=========  =====================================  ==================================
server     %LOCALAPPDATA%\\Kairos\\Server           ~/.local/share/kairos-server
app        %LOCALAPPDATA%\\Kairos\\App              ~/.local/share/kairos
=========  =====================================  ==================================

(``$XDG_DATA_HOME`` replaces ``~/.local/share`` when set; on macOS it is
``~/Library/Application Support/Kairos Server`` and ``.../Kairos``.)
"""

import os
import sys
from pathlib import Path

#: Above this size the log is started afresh (the old one kept as ``.old``).
MAX_LOG_BYTES = 5 * 1024 * 1024


def is_installed() -> bool:
    """True when running as an installed program rather than from the source."""
    return bool(getattr(sys, "frozen", False))


def user_data_dir(windows: str, unix: str, mac: str) -> Path:
    """This person's data folder for an app, by operating system (not created)."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / windows
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / mac
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / unix


def send_output_to_log(log_path: Path) -> None:
    """Give a windowed program somewhere to write.

    An installed program started from the Start menu or a desktop icon has no
    console: Python's ``sys.stdout``/``sys.stderr`` are None, and anything
    that prints (uvicorn's log, a stray warning) would crash it. Point them at
    a log file instead -- which is also where to look when something goes
    wrong. Does nothing when there is a console.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if log_path.exists() and log_path.stat().st_size > MAX_LOG_BYTES:
            log_path.replace(log_path.with_suffix(log_path.suffix + ".old"))
    except OSError:
        pass
    # Stays open for the life of the program, so no "with".
    log = open(log_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log
