"""Single source of truth for where the server keeps its files: the SQLite
database, the encryption key, the TLS certificate and (by default) uploads.

Both the application engine (``session.py``) and Alembic
(``migrations/env.py``) import from here.

Where (``DATA_DIR``):

* Run from the source code: ``server/db/``, as always.
* Run as the installed "Kairos Server" program: the person's own data folder
  (``shared.app_dirs``; e.g. ``%LOCALAPPDATA%\\Kairos\\Server`` on Windows),
  since the program's folder may be read-only. Added 2026-11-28 for the first
  release.
* ``KAIROS_DATA_DIR`` set: that folder, either way (e.g. to run a second
  server on one computer, or to try the installed layout from source).

Paths are absolute, never relative to the working directory: SQLAlchemy
resolves a relative ``sqlite:///some/rel/path.db`` URL against the caller's
CWD, and when the URL was written directly into ``alembic.ini``, running
alembic from anywhere except the repo root silently created and migrated a
*different* database file than the one the app reads.
"""

import os
from pathlib import Path

from shared.app_dirs import is_installed, user_data_dir

#: The folder with the source code (``<repo>``).
REPO_ROOT = Path(__file__).resolve().parents[2]


def _data_dir() -> Path:
    override = os.environ.get("KAIROS_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if is_installed():
        return user_data_dir(windows="Kairos\\Server", unix="kairos-server", mac="Kairos Server")
    return Path(__file__).resolve().parent


#: Where the server keeps its files (see the module docstring).
DATA_DIR = _data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)

#: Kept for older imports: the database's folder is the data folder.
DB_DIR = DATA_DIR

#: Absolute path to the SQLite database file.
DB_PATH = DATA_DIR / "kairos.db"

#: SQLAlchemy URL. ``as_posix()`` keeps Windows backslashes out of the URL,
#: where they would otherwise be read as escape sequences.
DATABASE_URL = f"sqlite:///{DB_PATH.as_posix()}"

#: The at-rest encryption key (server/crypto.py) and TLS certificate (server/tls.py).
KEY_PATH = DATA_DIR / "kairos.key"
TLS_DIR = DATA_DIR / "tls"
#: The installed server's log (it has no console to print to).
LOG_PATH = DATA_DIR / "kairos-server.log"

#: The upload folder every database starts with (migration 80896866bfa4).
DEFAULT_UPLOAD_ROOT = "server/db/uploads"


def resolve_upload_root(value: str) -> Path:
    """The absolute folder an upload-folder setting means.

    The default (``server/db/uploads``) means ``uploads`` in the data folder,
    wherever that is. Other relative paths are taken from the source folder
    (from source) or the data folder (installed) -- never from whatever
    folder the server happened to be started in.
    """
    path = Path(value).expanduser()
    if path.is_absolute():
        return path.resolve()
    if path.as_posix() == DEFAULT_UPLOAD_ROOT:
        return (DATA_DIR / "uploads").resolve()
    base = DATA_DIR if (is_installed() or os.environ.get("KAIROS_DATA_DIR")) else REPO_ROOT
    return (base / path).resolve()
