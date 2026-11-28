"""The Files tab of the Projects screen (2026-11-28). Display only;
ProjectFilesViewModel does the work.

Top to bottom: where the project's folder is on this computer (open it,
or move where new project folders go), what's happened since the last save
and push, the changed files with a box to describe them and Save version /
Pull / Push, and the history of saved versions -- pick one to open a file
as it was, or bring a file, folder or the whole project back to it.

Before the files are on this computer it explains the one step needed:
choose a folder, then "Get project files". If git is missing (here or on the
server), it says how to get it instead.
"""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from client.files import Version
from client.viewmodels.project_files_viewmodel import GIT_MISSING, ProjectFilesViewModel
from client.views.teams_view import ask_yes_no
from client.views.widgets import ElidedLabel, ErrorLabel

PATH_ROLE = Qt.ItemDataRole.UserRole
VERSION_ROLE = Qt.ItemDataRole.UserRole + 1

#: How a changed file is described in the list.
CHANGE_WORDS = {"changed": "Changed", "new": "New", "deleted": "Deleted"}


def version_label(version: Version) -> str:
    """A version's line in the history: when, who, and what they said."""
    when = version.when.astimezone().strftime("%b %d, %Y %H:%M")
    return f"{when}  -  {version.author}  -  {version.message}"


class ProjectFilesPanel(QWidget):
    """The Files tab."""

    def __init__(self, viewmodel: ProjectFilesViewModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewmodel = viewmodel
        #: Replaced in tests: asks to confirm, picks a folder, opens a file or folder.
        self.confirm: Callable[[str, str], bool] = lambda title, question: ask_yes_no(
            self, title, question
        )
        self.choose_folder: Callable[[], str] = lambda: QFileDialog.getExistingDirectory(
            self, "Choose where Kairos keeps project files"
        )
        self.open_path: Callable[[Path], None] = lambda path: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(path))
        )
        #: True while the project is completed, so its files can't be changed.
        self.read_only = False

        # Shown instead of everything else when something is missing.
        self.message_label = QLabel()
        self.message_label.setWordWrap(True)
        self.choose_root_button = QPushButton("Choose folder...")
        self.set_up_button = QPushButton("Get project files")
        self.setup_panel = QWidget()
        setup = QVBoxLayout(self.setup_panel)
        setup.setContentsMargins(0, 0, 0, 0)
        setup.addWidget(self.message_label)
        setup_buttons = QHBoxLayout()
        setup_buttons.addWidget(self.choose_root_button)
        setup_buttons.addWidget(self.set_up_button)
        setup_buttons.addStretch()
        setup.addLayout(setup_buttons)
        setup.addStretch()

        # The project's folder.
        self.folder_label = ElidedLabel()
        self.open_folder_button = QPushButton("Open folder")
        self.change_root_button = QPushButton("Change folder...")
        self.change_root_button.setToolTip(
            "Where new project folders go on this computer. Folders already made stay put."
        )
        self.refresh_button = QPushButton("Refresh")
        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("On this computer:"))
        folder_row.addWidget(self.folder_label, stretch=1)
        folder_row.addWidget(self.open_folder_button)
        folder_row.addWidget(self.change_root_button)
        folder_row.addWidget(self.refresh_button)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("font-weight: 600;")

        # Changes since the last saved version.
        self.changes_list = QListWidget()
        self.message_input = QLineEdit()
        self.message_input.setPlaceholderText('Describe your changes (e.g. "Updated the budget")')
        self.message_input.setMaxLength(500)
        self.save_button = QPushButton("Save version")
        self.pull_button = QPushButton("Pull")
        self.pull_button.setToolTip("Get the newest versions from the server")
        self.push_button = QPushButton("Push")
        self.push_button.setToolTip("Send your saved versions to the server")
        changes_box = QGroupBox("Changes not saved as a version yet")
        changes = QVBoxLayout(changes_box)
        changes.addWidget(self.changes_list)
        save_row = QHBoxLayout()
        save_row.addWidget(self.message_input, stretch=1)
        save_row.addWidget(self.save_button)
        changes.addLayout(save_row)
        sync_row = QHBoxLayout()
        sync_row.addWidget(self.pull_button)
        sync_row.addWidget(self.push_button)
        sync_row.addStretch()
        changes.addLayout(sync_row)

        # History of saved versions.
        self.history_list = QListWidget()
        self.version_files_list = QListWidget()
        self.open_version_button = QPushButton("Open this version of the file")
        self.restore_file_button = QPushButton("Restore this file")
        self.restore_folder_button = QPushButton("Restore its folder")
        self.restore_all_button = QPushButton("Restore everything to this version")
        history_box = QGroupBox("Saved versions (newest first)")
        history = QVBoxLayout(history_box)
        lists = QSplitter()
        lists.addWidget(self.history_list)
        lists.addWidget(self.version_files_list)
        lists.setSizes([420, 300])
        history.addWidget(lists, stretch=1)
        version_buttons = QHBoxLayout()
        version_buttons.addWidget(self.open_version_button)
        version_buttons.addWidget(self.restore_file_button)
        version_buttons.addWidget(self.restore_folder_button)
        version_buttons.addStretch()
        version_buttons.addWidget(self.restore_all_button)
        history.addLayout(version_buttons)

        self.ready_panel = QWidget()
        ready = QVBoxLayout(self.ready_panel)
        ready.setContentsMargins(0, 0, 0, 0)
        ready.addLayout(folder_row)
        ready.addWidget(self.status_label)
        body = QSplitter(Qt.Orientation.Vertical)
        body.addWidget(changes_box)
        body.addWidget(history_box)
        body.setSizes([260, 360])
        ready.addWidget(body, stretch=1)

        self.notice_label = QLabel()
        self.notice_label.setWordWrap(True)
        self.notice_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label = ErrorLabel()

        layout = QVBoxLayout(self)
        layout.addWidget(self.setup_panel)
        layout.addWidget(self.ready_panel, stretch=1)
        layout.addWidget(self.notice_label)
        layout.addWidget(self.error_label)

        self._buttons = [
            self.choose_root_button,
            self.set_up_button,
            self.open_folder_button,
            self.change_root_button,
            self.refresh_button,
            self.save_button,
            self.pull_button,
            self.push_button,
            self.open_version_button,
            self.restore_file_button,
            self.restore_folder_button,
            self.restore_all_button,
        ]

        self.choose_root_button.clicked.connect(self._choose_root)
        self.change_root_button.clicked.connect(self._choose_root)
        self.set_up_button.clicked.connect(viewmodel.set_up)
        self.open_folder_button.clicked.connect(self._open_folder)
        self.refresh_button.clicked.connect(viewmodel.refresh)
        self.save_button.clicked.connect(self._save)
        self.message_input.returnPressed.connect(self._save)
        self.pull_button.clicked.connect(self._pull)
        self.push_button.clicked.connect(self._push)
        self.history_list.currentItemChanged.connect(lambda *_: self._fill_version_files())
        self.version_files_list.currentItemChanged.connect(lambda *_: self._apply_buttons())
        self.open_version_button.clicked.connect(self._open_version)
        self.restore_file_button.clicked.connect(lambda: self._restore("file"))
        self.restore_folder_button.clicked.connect(lambda: self._restore("folder"))
        self.restore_all_button.clicked.connect(lambda: self._restore("all"))

        viewmodel.changed.connect(self._render)
        viewmodel.busy_changed.connect(lambda _busy: self._apply_buttons())
        viewmodel.error_changed.connect(self.error_label.show_message)
        viewmodel.notice_changed.connect(self.notice_label.setText)
        viewmodel.file_ready.connect(lambda path: self.open_path(Path(path)))
        self._render()

    # ------------------------------------------------------------- render

    def _render(self) -> None:
        state = self.viewmodel.state
        problem = self._setup_message()
        self.setup_panel.setVisible(problem is not None)
        self.ready_panel.setVisible(problem is None)
        if problem is not None:
            self.message_label.setText(problem)
        if state.folder is not None:
            self.folder_label.set_full_text(str(state.folder))
            self._fill_changes()
            self._fill_history()
        self.status_label.setText(self._status_text())
        self._apply_buttons()

    def _setup_message(self) -> str | None:
        """Why the files aren't shown yet, or None when they are."""
        vm, state = self.viewmodel, self.viewmodel.state
        if vm.project is None:
            return "Choose a project."
        if not state.git_on_computer:
            return GIT_MISSING
        if not vm.loaded:
            return "Looking for this project's files..."
        if state.git_on_server is False:
            return (
                "The computer hosting Kairos doesn't have Git installed, so project files "
                "aren't available yet. Ask the person hosting to install it from git-scm.com."
            )
        if state.folder is not None:
            return None
        if state.root is None:
            return (
                "Choose a folder on this computer for Kairos to keep project files in. "
                "Each project gets its own folder inside it, with a folder for each task."
            )
        return (
            f"This project's files aren't on this computer yet. They will go in a folder "
            f"inside {state.root}."
        )

    def _status_text(self) -> str:
        state = self.viewmodel.state
        parts = []
        if state.waiting:
            files = ", ".join(path for c in state.waiting for path in c["file_paths"])
            parts.append(f"Your changes to {files} are waiting for a lead to choose.")
        if state.server_has_new:
            parts.append("The server has newer versions: pull to get them.")
        if state.ahead:
            word = "version" if state.ahead == 1 else "versions"
            parts.append(f"{state.ahead} saved {word} not pushed yet.")
        if state.changes:
            count = len(state.changes)
            parts.append(f"{count} changed file{'' if count == 1 else 's'} not saved as a version.")
        if not parts and state.folder is not None:
            parts.append("Up to date with the server.")
        if self.read_only:
            parts.append("This project is completed: you can pull, but not change its files.")
        return "  ".join(parts)

    def _fill_changes(self) -> None:
        self.changes_list.clear()
        for change in self.viewmodel.state.changes:
            item = QListWidgetItem(
                f"{CHANGE_WORDS.get(change.status, change.status)}: " f"{change.path}"
            )
            item.setData(PATH_ROLE, change.path)
            self.changes_list.addItem(item)

    def _fill_history(self) -> None:
        selected = self._selected_version()
        self.history_list.blockSignals(True)
        self.history_list.clear()
        for version in self.viewmodel.state.history:
            item = QListWidgetItem(version_label(version))
            item.setData(VERSION_ROLE, version)
            self.history_list.addItem(item)
            if selected is not None and version.oid == selected.oid:
                self.history_list.setCurrentItem(item)
        self.history_list.blockSignals(False)
        self._fill_version_files()

    def _fill_version_files(self) -> None:
        self.version_files_list.clear()
        version = self._selected_version()
        for status, path in version.files if version else ():
            item = QListWidgetItem(f"{status.capitalize()}: {path}")
            item.setData(PATH_ROLE, path)
            self.version_files_list.addItem(item)
        self._apply_buttons()

    def _selected_version(self) -> Version | None:
        item = self.history_list.currentItem()
        return item.data(VERSION_ROLE) if item else None

    def _selected_file(self) -> str | None:
        item = self.version_files_list.currentItem()
        return item.data(PATH_ROLE) if item else None

    def _apply_buttons(self) -> None:
        vm = self.viewmodel
        busy = vm.busy
        state = vm.state
        has_version = self._selected_version() is not None
        file = self._selected_file()
        for button in self._buttons:
            button.setEnabled(not busy)
        self.set_up_button.setVisible(state.root is not None and state.folder is None)
        self.choose_root_button.setVisible(state.root is None)
        changes_allowed = not busy and not self.read_only
        self.save_button.setEnabled(changes_allowed and bool(state.changes))
        self.push_button.setEnabled(changes_allowed)
        self.open_version_button.setEnabled(not busy and has_version and file is not None)
        self.restore_file_button.setEnabled(changes_allowed and has_version and file is not None)
        self.restore_folder_button.setEnabled(
            changes_allowed and has_version and file is not None and "/" in file
        )
        self.restore_all_button.setEnabled(changes_allowed and has_version)

    def set_read_only(self, read_only: bool) -> None:
        """A completed project: pulling still works, changing its files doesn't."""
        self.read_only = read_only
        self.status_label.setText(self._status_text())
        self._apply_buttons()

    # ------------------------------------------------------------ actions

    def _choose_root(self) -> None:
        folder = self.choose_folder()
        if folder:
            self.viewmodel.choose_root(folder)

    def _open_folder(self) -> None:
        folder = self.viewmodel.state.folder
        if folder is not None:
            self.open_path(folder)

    def _save(self) -> None:
        self.viewmodel.save_version(self.message_input.text())
        if self.viewmodel.busy:
            self.message_input.clear()

    def _save_first_message(self, action: str) -> str | None | bool:
        """With unsaved changes, ask to save them first. Returns the message to
        save them with, None (nothing to save), or False (the user said no)."""
        if not self.viewmodel.has_unsaved_changes():
            return None
        if not self.confirm(
            "Save your changes first?",
            f"You have changes that aren't saved as a version. Save them as a version and "
            f"then {action}?",
        ):
            return False
        return self.message_input.text().strip() or f"Saved before {action}ing"

    def _pull(self) -> None:
        save_first = self._save_first_message("pull")
        if save_first is not False:
            self.viewmodel.pull(save_first)
            self.message_input.clear()

    def _push(self) -> None:
        save_first = self._save_first_message("push")
        if save_first is not False:
            self.viewmodel.push(save_first)
            self.message_input.clear()

    def _open_version(self) -> None:
        version, file = self._selected_version(), self._selected_file()
        if version is not None and file is not None:
            self.viewmodel.open_version(version, file)

    def _restore(self, what: str) -> None:
        version, file = self._selected_version(), self._selected_file()
        if version is None:
            return
        if self.viewmodel.has_unsaved_changes():
            self.error_label.show_message("Save a version of your changes before restoring.")
            return
        path = None
        if what == "file":
            path = file
        elif what == "folder" and file is not None:
            path = file.rsplit("/", 1)[0]
        target = f'"{path}"' if path else "every file in the project"
        if self.confirm(
            "Restore an earlier version",
            f"Bring back {target} as it was on {version_label(version)}? This is saved as a "
            "new version, so nothing is lost: you can always go back.",
        ):
            self.viewmodel.restore(version, path)
