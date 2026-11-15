"""The launch commands in pyproject.toml (context.md goal #8: the same on
Windows and Linux) point at functions that exist, and the headless server
uses the same defaults as the server window."""

import importlib
import tomllib
from pathlib import Path

import pytest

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


def test_the_headless_server_never_trusts_proxy_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    seen: dict = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.update(options))
    server_main.serve(["--port", "8123"])
    assert seen == {"host": "0.0.0.0", "port": 8123, "proxy_headers": False}


def test_upgrade_db_runs_alembic_upgrade_head(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from server.db import upgrade

    calls: list = []
    monkeypatch.setattr(upgrade.command, "upgrade", lambda config, rev: calls.append(rev))
    upgrade.main()
    assert calls == ["head"]
    assert "up to date" in capsys.readouterr().out
