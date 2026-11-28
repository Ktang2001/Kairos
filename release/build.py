"""Builds Kairos's installers for the computer it runs on (2026-11-28).

    pip install -e ".[build]"
    python release/build.py

On Windows this makes two installers (needs Inno Setup 6.3+, ``iscc``):

    dist/installers/Kairos-<version>-windows-x64-setup.exe
    dist/installers/Kairos-Server-<version>-windows-x64-setup.exe

On Linux, two AppImages (needs ``appimagetool``, or ``APPIMAGETOOL`` set to it):

    dist/installers/Kairos-<version>-linux-x86_64.AppImage
    dist/installers/Kairos-Server-<version>-linux-x86_64.AppImage

Steps: icons (release/make_icons.py), then PyInstaller (release/kairos.spec)
builds each program's folder in dist/, then the installers are made from
those folders. ``--programs-only`` stops after PyInstaller (to try the
programs without installing). ``--tag v0.1.0`` checks the tag being released
matches ``shared/version.py`` first. GitHub Actions runs this for releases
(.github/workflows/build.yml; docs/RELEASING.md).
"""

import argparse
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared.version import VERSION


@dataclass(frozen=True)
class App:
    """One of the two programs, and what it is called where."""

    #: Its name for people ("Kairos Server").
    title: str
    #: In installer file names ("Kairos-Server").
    file_name: str
    #: Its folder and .exe name on Windows (release/kairos.spec).
    windows_folder: str
    #: Its folder and program name on Linux (release/kairos.spec).
    linux_name: str
    #: Its .desktop file and icon name on Linux; matches the app's
    #: ``setDesktopFileName`` so taskbars find its icon.
    desktop_id: str
    #: Inno Setup's AppId. Never change it: it's how a newer installer finds
    #: and replaces the version already installed.
    windows_id: str


APPS = (
    App(
        "Kairos",
        "Kairos",
        "Kairos",
        "kairos",
        "kairos-client",
        "CD7C336C-F39C-4377-A271-8DFD101A7B33",
    ),
    App(
        "Kairos Server",
        "Kairos-Server",
        "Kairos Server",
        "kairos-server",
        "kairos-server",
        "020D12E6-FD5A-4D76-9E95-F1B57F55EBBB",
    ),
)

DIST = ROOT / "dist"
WORK = ROOT / "build" / "pyinstaller"
ICONS = ROOT / "build" / "icons"
OUT = DIST / "installers"


def run(command: list[str], **kwargs) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True, **kwargs)


def check_tag(tag: str) -> None:
    if tag != f"v{VERSION}":
        raise SystemExit(
            f"The tag {tag} doesn't match the version in shared/version.py ({VERSION}). "
            f"Tag v{VERSION}, or change the version first (docs/RELEASING.md)."
        )


def build_programs() -> None:
    run([sys.executable, str(ROOT / "release" / "make_icons.py")])
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(DIST),
            "--workpath",
            str(WORK),
            str(ROOT / "release" / "kairos.spec"),
        ]
    )


# ------------------------------------------------------------------ Windows


def find_iscc() -> str:
    """Inno Setup's compiler: ``ISCC`` if set, on the PATH, or where its installer puts it."""
    found = os.environ.get("ISCC") or shutil.which("iscc")
    if found and Path(found).exists():
        return found
    for program_files in (r"C:\Program Files (x86)", r"C:\Program Files"):
        for candidate in sorted(Path(program_files).glob("Inno Setup*/ISCC.exe"), reverse=True):
            return str(candidate)
    raise SystemExit("Inno Setup's iscc wasn't found: install Inno Setup 6.3+, or set ISCC.")


def windows_installer(app: App, iscc: str) -> Path:
    name = f"{app.file_name}-{VERSION}-windows-x64-setup"
    run(
        [
            iscc,
            "/Q",
            f"/DAppName={app.title}",
            # "{{" is Inno Setup's literal "{": the id is "{GUID}".
            f"/DAppId={{{{{app.windows_id}}}",
            f"/DAppVersion={VERSION}",
            f"/DAppExe={app.windows_folder}.exe",
            f"/DSourceDir={DIST / app.windows_folder}",
            f"/DOutputDir={OUT}",
            f"/DOutputName={name}",
            f"/DIconFile={ICONS / 'kairos.ico'}",
            f"/DLicenseFile={ROOT / 'LICENSE'}",
            str(ROOT / "release" / "windows" / "installer.iss"),
        ]
    )
    return OUT / f"{name}.exe"


# -------------------------------------------------------------------- Linux


def find_appimagetool() -> str:
    found = os.environ.get("APPIMAGETOOL") or shutil.which("appimagetool")
    if not found:
        raise SystemExit("appimagetool wasn't found: download it, or set APPIMAGETOOL.")
    return found


def linux_appimage(app: App, tool: str) -> Path:
    """Wrap the program's folder as an AppImage: one file people make executable and run."""
    appdir = ROOT / "build" / "appimage" / f"{app.linux_name}.AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    shutil.copytree(DIST / app.linux_name, appdir / "usr" / "lib" / app.linux_name)
    apprun = appdir / "AppRun"
    template = (ROOT / "release" / "linux" / "AppRun").read_text()
    apprun.write_text(template.replace("@NAME@", app.linux_name))
    apprun.chmod(apprun.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    shutil.copy(ROOT / "release" / "linux" / f"{app.desktop_id}.desktop", appdir)
    shutil.copy(ICONS / "kairos.png", appdir / f"{app.desktop_id}.png")
    (appdir / ".DirIcon").symlink_to(f"{app.desktop_id}.png")
    target = OUT / f"{app.file_name}-{VERSION}-linux-x86_64.AppImage"
    env = {**os.environ, "ARCH": "x86_64"}
    run([tool, "--no-appstream", str(appdir), str(target)], env=env)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tag", help="the release tag being built, e.g. v0.1.0")
    parser.add_argument("--programs-only", action="store_true", help="skip the installers")
    args = parser.parse_args()
    if args.tag:
        check_tag(args.tag)

    build_programs()
    if args.programs_only:
        return
    OUT.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        iscc = find_iscc()
        made = [windows_installer(app, iscc) for app in APPS]
    elif sys.platform.startswith("linux"):
        tool = find_appimagetool()
        made = [linux_appimage(app, tool) for app in APPS]
    else:
        raise SystemExit("Installers are made on Windows and Linux only.")
    print("\nMade:")
    for path in made:
        print(f"  {path}  ({path.stat().st_size / 1_000_000:.0f} MB)")


if __name__ == "__main__":
    main()
