"""The launch commands in pyproject.toml (context.md goal #8: the same on
Windows and Linux) point at functions that exist, and the headless server
uses the same defaults as the server window."""

import importlib
import tomllib
from pathlib import Path

import pytest
import uvicorn

from server import gui
from server import main as server_main

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _commands() -> dict[str, str]:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    return {**project.get("scripts", {}), **project.get("gui-scripts", {})}


def test_every_launch_command_is_declared() -> None:
    assert set(_commands()) == {
        "kairos-server",
        "kairos-client",
        "kairos-server-headless",
        "kairos-upgrade-db",
    }


@pytest.mark.parametrize("name", sorted(_commands()))
def test_each_command_points_at_a_function(name: str) -> None:
    module_name, function_name = _commands()[name].split(":")
    assert callable(getattr(importlib.import_module(module_name), function_name))


def test_the_headless_server_listens_where_the_window_does() -> None:
    assert (server_main.HEADLESS_HOST, server_main.HEADLESS_PORT) == (gui.HOST, gui.PORT)


def _run_headless(monkeypatch: pytest.MonkeyPatch, tmp_path, problem=None) -> dict:
    """Run ``serve`` with uvicorn, the certificate folder and the database check
    replaced; returns what uvicorn was asked to do."""
    from server.db import config, schema_check

    seen: dict = {}
    monkeypatch.setattr(config, "TLS_DIR", tmp_path)
    monkeypatch.setattr(schema_check, "database_problem", lambda bind: problem)
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.update(options))
    server_main.serve(["--port", "8123"])
    return seen


def test_the_headless_server_never_trusts_proxy_headers(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    seen = _run_headless(monkeypatch, tmp_path)
    assert (seen["host"], seen["port"], seen["proxy_headers"]) == ("0.0.0.0", 8123, False)


def test_the_headless_server_only_speaks_https(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys
) -> None:
    seen = _run_headless(monkeypatch, tmp_path)
    assert seen["ssl_certfile"] == str(tmp_path / "cert.pem")
    assert seen["ssl_keyfile"] == str(tmp_path / "key.pem")
    assert (tmp_path / "cert.pem").exists() and (tmp_path / "key.pem").exists()
    out = capsys.readouterr().out
    assert "https://0.0.0.0:8123" in out and "fingerprint" in out


def test_the_headless_server_uses_the_window_s_certificate() -> None:
    from server.db.config import TLS_DIR

    assert (gui.CERT_PATH, gui.KEY_PATH) == (TLS_DIR / "cert.pem", TLS_DIR / "key.pem")


def test_the_headless_server_refuses_an_old_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    with pytest.raises(SystemExit, match="kairos-upgrade-db"):
        _run_headless(monkeypatch, tmp_path, problem="Run kairos-upgrade-db first")


@pytest.mark.parametrize(
    ("note", "printed"),
    [(None, "Database is up to date."), ("Upgraded the database.", "Upgraded the database.")],
)
def test_upgrade_db_says_what_it_did(
    monkeypatch: pytest.MonkeyPatch, capsys, note: str | None, printed: str
) -> None:
    from server.db import upgrade

    monkeypatch.setattr(upgrade, "upgrade_database", lambda: note)
    upgrade.main()
    assert capsys.readouterr().out.strip() == printed


def test_upgrade_db_leaves_a_newer_database_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    from server.db import upgrade

    def too_new():
        raise upgrade.DatabaseTooNew("abc123")

    monkeypatch.setattr(upgrade, "upgrade_database", too_new)
    with pytest.raises(SystemExit) as stopped:
        upgrade.main()
    assert "newer version of Kairos" in str(stopped.value)
