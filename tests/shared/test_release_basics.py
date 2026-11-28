"""Tests for what the installed programs rely on (2026-11-28, first release):
where they keep their files, their version, and their icons."""

import struct
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from shared import app_dirs
from shared.version import VERSION

ROOT = Path(__file__).resolve().parents[2]


def test_the_version_matches_pyproject() -> None:
    """A release is tagged v<VERSION>; pyproject.toml must say the same."""
    with open(ROOT / "pyproject.toml", "rb") as file:
        assert tomllib.load(file)["project"]["version"] == VERSION


def test_running_from_source_is_not_the_installed_program(monkeypatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert app_dirs.is_installed() is False
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert app_dirs.is_installed() is True


def test_windows_keeps_data_in_local_app_data(monkeypatch, tmp_path: Path) -> None:
    # Only this module sees "Windows": pathlib itself must stay on this system.
    fake_os = SimpleNamespace(name="nt", environ={"LOCALAPPDATA": str(tmp_path)})
    monkeypatch.setattr(app_dirs, "os", fake_os)
    folder = app_dirs.user_data_dir(windows="Kairos-Server", unix="kairos-server", mac="K")
    assert folder == tmp_path / "Kairos-Server"


def test_linux_keeps_data_in_xdg_data_home(monkeypatch, tmp_path: Path) -> None:
    # Only this module sees "Linux": pathlib itself must stay on this system.
    monkeypatch.setattr(app_dirs, "sys", SimpleNamespace(platform="linux"))
    fake_os = SimpleNamespace(name="posix", environ={"XDG_DATA_HOME": str(tmp_path)})
    monkeypatch.setattr(app_dirs, "os", fake_os)
    assert app_dirs.user_data_dir("W", "kairos-server", "M") == tmp_path / "kairos-server"
    fake_os.environ.clear()
    expected = Path.home() / ".local" / "share" / "kairos"
    assert app_dirs.user_data_dir("W", "kairos", "M") == expected


def test_a_program_without_a_console_writes_to_a_log(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    log = tmp_path / "logs" / "kairos.log"
    app_dirs.send_output_to_log(log)
    print("hello from the app")
    sys.stderr.write("a warning\n")
    sys.stdout.flush()
    assert log.read_text() == "hello from the app\na warning\n"


def test_a_program_with_a_console_keeps_it(monkeypatch, tmp_path: Path) -> None:
    before = sys.stdout
    app_dirs.send_output_to_log(tmp_path / "kairos.log")
    assert sys.stdout is before
    assert not (tmp_path / "kairos.log").exists()


def test_a_big_log_is_started_afresh(monkeypatch, tmp_path: Path) -> None:
    log = tmp_path / "kairos.log"
    log.write_text("x" * (app_dirs.MAX_LOG_BYTES + 1))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    app_dirs.send_output_to_log(log)
    print("new")
    sys.stdout.flush()
    assert log.read_text() == "new\n"
    assert (tmp_path / "kairos.log.old").stat().st_size == app_dirs.MAX_LOG_BYTES + 1


def test_the_windows_icon_holds_every_size(qapp, tmp_path: Path) -> None:
    """(``qapp``: pytest-qt's shared application, which drawing needs.)"""
    pytest.importorskip("PySide6.QtSvg")
    sys.path.insert(0, str(ROOT / "release"))
    try:
        import make_icons
    finally:
        sys.path.remove(str(ROOT / "release"))
    pngs = {size: make_icons.render_png(size) for size in (16, 256)}
    ico = make_icons.ico_bytes(pngs)
    reserved, kind, count = struct.unpack("<HHH", ico[:6])
    assert (reserved, kind, count) == (0, 1, 2)
    width_16, *_rest, _size_16, offset_16 = struct.unpack("<BBBBHHII", ico[6:22])
    width_256 = ico[22]
    assert (width_16, width_256) == (16, 0)  # 0 means 256
    assert ico[offset_16 : offset_16 + 8] == b"\x89PNG\r\n\x1a\n"
