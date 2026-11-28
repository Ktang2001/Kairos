"""Brings the installed server's database up to date by itself (2026-11-28).

From the source code, a database that is behind is refused with the command
to upgrade it (server/db/schema_check.py), so a developer decides when. The
installed "Kairos Server" program has no ``alembic`` command to run, so it
calls ``upgrade_database`` when it starts instead: a new database is created,
and an existing one is first copied to ``kairos.db.bak-<date>`` and then
upgraded. A database newer than the program (someone went back to an older
version) is left alone and explained.

From the source code, ``kairos-upgrade-db`` (``main`` below) does the same on
demand: the same on Windows and Linux, from any folder, and with the same copy
of the old database made first.
"""

import sqlite3
from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine

from server.db.config import DATABASE_URL, DB_PATH
from server.db.schema_check import ALEMBIC_INI, code_head, known_revisions


class DatabaseTooNew(Exception):
    """The database was upgraded by a newer Kairos than this one."""


def _config(url: str) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("sqlalchemy.url", url)
    return config


def current_revision(url: str = DATABASE_URL) -> str | None:
    """The migration the database is at (None: new, or never versioned)."""
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()


def back_up(db_path: Path) -> Path:
    """Copy the database (safely, even while open) next to itself; return the copy."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = db_path.with_name(f"{db_path.name}.bak-{stamp}")
    source = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(backup)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    return backup


def upgrade_database(db_path: Path = DB_PATH, url: str = DATABASE_URL) -> str | None:
    """Create or upgrade the database to this program's version.

    Returns what was done, for the window to say ("Created ...", "Upgraded
    ..."), or None when it was already up to date. Raises
    ``DatabaseTooNew`` rather than touch a database from a newer Kairos.
    """
    head = code_head()
    existed = db_path.exists() and db_path.stat().st_size > 0
    current = current_revision(url) if existed else None
    if current == head:
        return None
    if current is not None and current not in known_revisions():
        raise DatabaseTooNew(current)
    backup = back_up(db_path) if existed else None
    command.upgrade(_config(url), "head")
    if backup is None:
        return f"Created a new database at {db_path}."
    return f"Upgraded the database to this version (a copy of the old one is at {backup})."


def main() -> None:
    """``kairos-upgrade-db``: create or upgrade the database, saying what was done."""
    try:
        note = upgrade_database()
    except DatabaseTooNew as exc:
        raise SystemExit(
            f"This database was last used by a newer version of Kairos (database version "
            f"{exc}). It was left alone - update Kairos to use it."
        ) from None
    print(note or "Database is up to date.")


if __name__ == "__main__":
    main()
