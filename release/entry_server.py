"""What the installed "Kairos Server" program runs (PyInstaller's entry point).

Gives the windowed program a log file to write to before anything else (it
has no console; see shared/app_dirs.py) -- in its data folder, next to its
database -- then starts the server window as ``python -m server.gui`` does.
It creates or upgrades its database itself (server/gui.py ``prepare_database``).
"""

from server.db.config import LOG_PATH
from shared.app_dirs import send_output_to_log

send_output_to_log(LOG_PATH)

from server.gui import main

main()
