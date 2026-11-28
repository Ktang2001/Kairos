"""What the installed "Kairos" program runs (PyInstaller's entry point).

Gives the windowed program a log file to write to before anything else (it
has no console; see shared/app_dirs.py), then starts the app exactly as
``python -m client.main`` does.
"""

from shared.app_dirs import send_output_to_log, user_data_dir

send_output_to_log(user_data_dir(windows="Kairos\\App", unix="kairos", mac="Kairos") / "kairos.log")

from client.main import main

main()
