"""Folder names that work on every computer, used by both sides (2026-11-28).

The server names each task's folder in a project's files with this
(server/services/project_files_service.py); the client names each project's
folder on someone's computer the same way (client/files/local_repo.py).
"""

import re

#: A folder name's limit: well inside Windows' path-length limits.
MAX_FOLDER_NAME_LENGTH = 80

#: Characters Windows refuses in a file name, and control characters.
ILLEGAL_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
#: Names Windows reserves for devices, with or without an extension.
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{n}" for n in range(1, 10)}
    | {f"LPT{n}" for n in range(1, 10)}
)


def safe_folder_name(title: str, fallback: str) -> str:
    """A folder name made from ``title`` that works on Windows, macOS and Linux.

    Characters Windows refuses become spaces, runs of spaces become one,
    leading dots (hidden folders) and trailing dots and spaces (which Windows
    drops) go, reserved device names get an underscore, and the result is cut
    to ``MAX_FOLDER_NAME_LENGTH``. A title with nothing usable left becomes
    ``fallback``.
    """
    name = " ".join(ILLEGAL_CHARACTERS.sub(" ", title).split())
    name = name[:MAX_FOLDER_NAME_LENGTH].lstrip(". ").rstrip(". ")
    if not name:
        return fallback
    if name.split(".")[0].strip().upper() in _RESERVED:
        name = f"_{name}"
    return name
