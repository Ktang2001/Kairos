"""``kairos-upgrade-db``: bring the database up to date (``alembic upgrade head``).

The same on Windows and Linux, from any folder: the settings file is found next
to this module, and the database path comes from server/db/config.py. The
server refuses to start on a database that needs this (server/db/schema_check.py).
Back up server/db/kairos.db first if it holds data you care about.
"""

from alembic import command
from alembic.config import Config

from server.db.schema_check import ALEMBIC_INI


def main() -> None:
    """Upgrade the database to the newest migration."""
    command.upgrade(Config(str(ALEMBIC_INI)), "head")
    print("Database is up to date.")


if __name__ == "__main__":
    main()
