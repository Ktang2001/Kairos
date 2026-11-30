"""Tests for the installed "Kairos Server" program's own needs (2026-11-28):
where it keeps its files, creating and upgrading its database by itself, and
making the first admin from the server window."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pytestqt.qtbot import QtBot

from server.db import config as db_config
from server.db import upgrade
from server.db.schema_check import ALEMBIC_INI, code_head
from server.services import user_service
from shared.roles import ROLE_ADMIN
from tests.server.conftest import Account
from tests.server.test_gui import server_window  # noqa: F401 - the fixture

ROOT = Path(__file__).resolve().parents[2]


def _data_dir_of_a_fresh_python(env: dict[str, str]) -> str:
    """Where server/db/config.py puts the data, in a new Python with ``env``."""
    code = (
        "import sys; sys.frozen = len(sys.argv) > 1; "
        "from server.db import config; print(config.DATA_DIR)"
    )
    args = [sys.executable, "-c", code] + (["frozen"] if env.pop("_FROZEN", None) else [])
    result = subprocess.run(
        args, cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def test_from_source_the_data_stays_in_server_db() -> None:
    env = {k: v for k, v in os.environ.items() if k != "KAIROS_DATA_DIR"}
    env.pop("KAIROS_DATA_DIR", None)
    out = subprocess.run(
        [sys.executable, "-c", "from server.db import config; print(config.DATA_DIR)"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert Path(out.stdout.strip()) == ROOT / "server" / "db"


def test_installed_the_data_goes_in_the_persons_data_folder(tmp_path: Path) -> None:
    folder = _data_dir_of_a_fresh_python({"XDG_DATA_HOME": str(tmp_path), "_FROZEN": "1"})
    if os.name == "nt":
        assert folder.endswith("Server")
    else:
        assert Path(folder) == tmp_path / "kairos-server"
        assert Path(folder).is_dir()


def test_kairos_data_dir_overrides_both(tmp_path: Path) -> None:
    folder = _data_dir_of_a_fresh_python({"KAIROS_DATA_DIR": str(tmp_path / "elsewhere")})
    assert Path(folder) == tmp_path / "elsewhere"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("server/db/uploads", "DATA/uploads"),
        ("my-files", "REPO/my-files"),
        ("ABSOLUTE", "ABSOLUTE"),
    ],
)
def test_the_upload_folder_never_depends_on_where_the_server_was_started(
    monkeypatch, tmp_path: Path, value: str, expected: str
) -> None:
    monkeypatch.setattr(db_config, "DATA_DIR", tmp_path / "data")
    monkeypatch.delenv("KAIROS_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)  # anywhere else
    absolute = str(tmp_path / "elsewhere" / "uploads")  # absolute on every system
    resolved = db_config.resolve_upload_root(value.replace("ABSOLUTE", absolute))
    wanted = (
        expected.replace("DATA", str(tmp_path / "data"))
        .replace("REPO", str(ROOT))
        .replace("ABSOLUTE", absolute)
    )
    assert resolved == Path(wanted).resolve()


def test_installed_relative_upload_folders_are_inside_the_data_folder(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(db_config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert db_config.resolve_upload_root("my-files") == (tmp_path / "data" / "my-files")


# ------------------------------------------------------------ the database


def _url(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def test_a_new_database_is_created_with_everything_in_it(tmp_path: Path) -> None:
    db = tmp_path / "kairos.db"
    note = upgrade.upgrade_database(db, _url(db))
    assert note == f"Created a new database at {db}."
    assert upgrade.current_revision(_url(db)) == code_head()
    tables = {row[0] for row in sqlite3.connect(db).execute("select name from sqlite_master")}
    assert {"users", "projects", "tasks", "file_conflicts", "server_settings"} <= tables
    assert list(tmp_path.glob("kairos.db.bak-*")) == []


def test_an_up_to_date_database_is_left_alone(tmp_path: Path) -> None:
    db = tmp_path / "kairos.db"
    upgrade.upgrade_database(db, _url(db))
    assert upgrade.upgrade_database(db, _url(db)) is None
    assert list(tmp_path.glob("kairos.db.bak-*")) == []


def test_an_old_database_is_copied_then_upgraded(tmp_path: Path) -> None:
    db = tmp_path / "kairos.db"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("sqlalchemy.url", _url(db))
    command.upgrade(config, "c3ae6a91adde")  # before this release's migrations
    sqlite3.connect(db).execute(
        "insert into teams (name, lead_id) values ('Alpha', 1)"
    ).connection.commit()

    note = upgrade.upgrade_database(db, _url(db))
    [backup] = list(tmp_path.glob("kairos.db.bak-*"))
    assert str(backup) in note
    assert upgrade.current_revision(_url(db)) == code_head()
    assert upgrade.current_revision(_url(backup)) == "c3ae6a91adde"
    assert sqlite3.connect(db).execute("select name from teams").fetchall() == [("Alpha",)]


def test_a_database_from_a_newer_kairos_is_not_touched(tmp_path: Path) -> None:
    db = tmp_path / "kairos.db"
    upgrade.upgrade_database(db, _url(db))
    connection = sqlite3.connect(db)
    connection.execute("update alembic_version set version_num = 'ffffffffffff'")
    connection.commit()
    connection.close()
    with pytest.raises(upgrade.DatabaseTooNew):
        upgrade.upgrade_database(db, _url(db))
    assert list(tmp_path.glob("kairos.db.bak-*")) == []


def test_from_source_the_window_does_not_upgrade_by_itself(monkeypatch) -> None:
    from server import gui

    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(gui, "upgrade_database", lambda: pytest.fail("must not upgrade"))
    assert gui.prepare_database() is None


def test_installed_the_window_upgrades_first(monkeypatch) -> None:
    from server import gui

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(gui, "upgrade_database", lambda: "Upgraded")
    assert gui.prepare_database() == "Upgraded"


# ------------------------------------------------------------ the first admin


def test_an_account_is_made_admin_by_email(client: TestClient, db_session, member: Account) -> None:
    user = user_service.make_admin_by_email(db_session, "  MAX@example.com ")
    assert user.role.name == ROLE_ADMIN
    assert client.get("/people/me", headers=member.headers).json()["role"] == ROLE_ADMIN


def test_an_unknown_email_is_refused(db_session) -> None:
    with pytest.raises(user_service.NoAccountWithEmail):
        user_service.make_admin_by_email(db_session, "nobody@example.com")


def test_the_server_window_makes_an_admin(
    qtbot: QtBot, server_window  # noqa: F811 - the fixture
) -> None:
    from server import gui

    # The window's own database (tests/server/test_gui.py's fixture).
    with gui.SessionLocal() as db:
        from server.services import auth_service

        auth_service.ensure_roles(db)
        auth_service.create_user(db, name="Lena", email="lena@example.com", password="x" * 12)
    server_window.admin_email_input.setText("lena@example.com")
    server_window.make_admin_button.click()
    assert "Lena (lena@example.com) is now an admin" in server_window.admin_status_label.text()
    with gui.SessionLocal() as db:
        from server.services import auth_service

        assert auth_service.get_user_by_email(db, "lena@example.com").role.name == ROLE_ADMIN

    server_window.admin_email_input.setText("nobody@example.com")
    server_window.make_admin_button.click()
    assert "No account has the email" in server_window.admin_status_label.text()
