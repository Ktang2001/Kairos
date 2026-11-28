# PyInstaller build of both programs (2026-11-28, first release).
#
#   python -m PyInstaller --noconfirm release/kairos.spec
#
# (release/build.py runs this, then makes the installers.) Builds two
# folders in dist/: "Kairos" (the app everyone uses) and "Kairos Server" (run
# by whoever hosts) -- on Linux "kairos" and "kairos-server". Each holds the
# program and everything it needs, Python included; build on each operating
# system for that system.
#
# Most of what each program needs is found by following its imports. Listed
# by hand below: data files (stylesheets, the icon, the database migrations,
# which Alembic reads as files) and modules that are only imported by name at
# run time (uvicorn's protocol choices, Alembic's migration helpers, the
# upload parser FastAPI loads when a route takes a file).

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent  # noqa: F821 - provided by PyInstaller
WINDOWS = os.name == "nt"
ICON = str(ROOT / "build" / "icons" / "kairos.ico") if WINDOWS else None

CLIENT_NAME = "Kairos" if WINDOWS else "kairos"
SERVER_NAME = "Kairos Server" if WINDOWS else "kairos-server"

RESOURCES = [(str(ROOT / "client" / "resources"), "client/resources")]
#: Never needed by either program; keeps them smaller.
EXCLUDES = ["tkinter", "pytest", "pytestqt", "_pytest", "IPython"]


def program(entry, name, datas, hiddenimports, excludes):
    analysis = Analysis(  # noqa: F821
        [str(ROOT / "release" / entry)],
        pathex=[str(ROOT)],
        datas=datas,
        hiddenimports=hiddenimports,
        excludes=EXCLUDES + excludes,
        noarchive=False,
    )
    pyz = PYZ(analysis.pure)  # noqa: F821
    exe = EXE(  # noqa: F821
        pyz,
        analysis.scripts,
        [],
        exclude_binaries=True,
        name=name,
        console=False,  # a window, not a terminal
        icon=ICON,
        upx=False,
    )
    return COLLECT(exe, analysis.binaries, analysis.datas, name=name, upx=False)  # noqa: F821


# The app everyone uses: no server code at all.
program(
    "entry_client.py",
    CLIENT_NAME,
    datas=RESOURCES,
    hiddenimports=[],
    excludes=["server", "fastapi", "uvicorn", "alembic", "docx", "pptx", "openpyxl", "odf"],
)

# The host's server.
program(
    "entry_server.py",
    SERVER_NAME,
    datas=RESOURCES
    + [
        (str(ROOT / "server" / "db" / "alembic.ini"), "server/db"),
        (str(ROOT / "server" / "db" / "migrations" / "env.py"), "server/db/migrations"),
        (str(ROOT / "server" / "db" / "migrations" / "versions"), "server/db/migrations/versions"),
    ]
    + collect_data_files("docx")
    + collect_data_files("pptx"),
    hiddenimports=collect_submodules("uvicorn")
    + collect_submodules("alembic", filter=lambda name: not name.startswith("alembic.testing"))
    + ["logging.config", "python_multipart", "multipart"],
    excludes=[],
)
