"""The admin Users screen (context.md goal #2): every account and its role.

A search box and a role filter narrow the list, and a key above it says
what each role can do. Each role is a drop-down. Changing one asks for
confirmation, then saves;
cancelling (or the server refusing) puts the drop-down back. Your own row
can't be changed -- the server refuses that too, so the last admin can never
demote themselves.
"""

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from client.api_client import is_connection_error
from client.viewmodels.users_viewmodel import UsersViewModel
from client.views.teams_view import ask_yes_no
from client.views.widgets import ErrorLabel
from shared.roles import ALL_ROLES, ROLE_DESCRIPTIONS, ROLE_DISPLAY_NAMES

NAME_COLUMN, EMAIL_COLUMN, ROLE_COLUMN = 0, 1, 2

#: Role names in the plural, for the counts line.
ROLE_PLURALS = {"admin": "admins", "project_lead": "project leads", "member": "members"}


def user_matches(user: dict, text: str, role: str | None) -> bool:
    """Every word of ``text`` is in the user's name or email (ignoring case),
    and they have ``role`` (None: any role)."""
    if role is not None and user["role"] != role:
        return False
    haystack = f"{user['name']} {user['email']}".casefold()
    return all(word in haystack for word in text.casefold().split())


def role_counts(users: list[dict]) -> str:
    """ "12 people: 1 admin, 3 project leads, 8 members" (roles with none left out)."""
    parts = []
    for role in ALL_ROLES:
        count = sum(1 for user in users if user["role"] == role)
        if count:
            name = ROLE_DISPLAY_NAMES[role].lower() if count == 1 else ROLE_PLURALS[role]
            parts.append(f"{count} {name}")
    people = f"{len(users)} " + ("person" if len(users) == 1 else "people")
    return f"{people}: {', '.join(parts)}" if parts else people


class UsersView(QWidget):
    """The admin Users tab: a table of accounts with a role drop-down each. Display only;
    UsersViewModel holds the logic.
    """

    def __init__(self, viewmodel: UsersViewModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewmodel = viewmodel
        #: Asks the user to confirm a role change. Replaced in tests.
        self.confirm: Callable[[str, str], bool] = lambda title, question: ask_yes_no(
            self, title, question
        )

        self.refresh_button = QPushButton("Refresh")
        header = QHBoxLayout()
        header.addWidget(QLabel("Everyone with an account. Change a role with its drop-down."))
        header.addStretch()
        header.addWidget(self.refresh_button)

        #: What each role can do, so an admin knows what a change means.
        self.roles_key = QFrame()
        self.roles_key.setFrameShape(QFrame.Shape.StyledPanel)
        key_layout = QGridLayout(self.roles_key)
        key_layout.setColumnStretch(1, 1)
        self.role_key_labels: dict[str, QLabel] = {}
        for row, role in enumerate(ALL_ROLES):
            name = QLabel(ROLE_DISPLAY_NAMES[role])
            name.setStyleSheet("font-weight: 600;")
            label = QLabel(ROLE_DESCRIPTIONS[role])
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            key_layout.addWidget(name, row, 0, Qt.AlignmentFlag.AlignTop)
            key_layout.addWidget(label, row, 1)
            self.role_key_labels[role] = label

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search by name or email")
        self.search_input.setClearButtonEnabled(True)
        self.role_filter = QComboBox()
        self.role_filter.addItem("All roles", None)
        for role in ALL_ROLES:
            self.role_filter.addItem(ROLE_DISPLAY_NAMES[role], role)
        self.count_label = QLabel()
        self.count_label.setProperty("muted", True)
        filter_row = QHBoxLayout()
        filter_row.addWidget(self.search_input, stretch=1)
        filter_row.addWidget(self.role_filter)
        filter_row.addWidget(self.count_label)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Email", "Role"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(
            NAME_COLUMN, QHeaderView.ResizeMode.Stretch
        )
        self.table.horizontalHeader().setSectionResizeMode(
            EMAIL_COLUMN, QHeaderView.ResizeMode.Stretch
        )
        # Wide enough for the longest role ("Project Lead") with its arrow.
        self.table.horizontalHeader().setSectionResizeMode(
            ROLE_COLUMN, QHeaderView.ResizeMode.ResizeToContents
        )

        self.error_label = ErrorLabel()
        self.loading_label = QLabel("Loading users…")

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addWidget(self.roles_key)
        layout.addLayout(filter_row)
        layout.addWidget(self.loading_label)
        layout.addWidget(self.table)
        layout.addWidget(self.error_label)

        self.refresh_button.clicked.connect(viewmodel.refresh)
        self.search_input.textChanged.connect(lambda _text: self._apply_filter())
        self.role_filter.currentIndexChanged.connect(lambda _index: self._apply_filter())
        viewmodel.users_changed.connect(self._show_users)
        viewmodel.busy_changed.connect(self._set_busy)
        viewmodel.error_changed.connect(self._show_error)

        #: role drop-down for each user id, so tests and code can find them.
        self.role_boxes: dict[int, QComboBox] = {}

    def role_box(self, user_id: int) -> QComboBox:
        """The role drop-down on this user's row."""
        return self.role_boxes[user_id]

    def _show_users(self, users: list[dict]) -> None:
        """Refill the table, one row per user; your own row's drop-down is disabled."""
        self.loading_label.setVisible(not self.viewmodel.loaded)
        self.table.setRowCount(len(users))
        self.role_boxes = {}
        for row, user in enumerate(users):
            # QTableWidgetItem text is always plain text, never rendered as HTML.
            self.table.setItem(row, NAME_COLUMN, QTableWidgetItem(user["name"]))
            self.table.setItem(row, EMAIL_COLUMN, QTableWidgetItem(user["email"]))

            box = QComboBox()
            for role in ALL_ROLES:
                box.addItem(ROLE_DISPLAY_NAMES[role], role)
            box.setCurrentIndex(ALL_ROLES.index(user["role"]))
            for index, role in enumerate(ALL_ROLES):
                box.setItemData(index, ROLE_DESCRIPTIONS[role], Qt.ItemDataRole.ToolTipRole)
            box.setToolTip(ROLE_DESCRIPTIONS[user["role"]])
            if user["id"] == self.viewmodel.my_id:
                box.setEnabled(False)
                box.setToolTip("You can't change your own role - ask another admin.")
            box.activated.connect(lambda _index, uid=user["id"], b=box: self._role_picked(uid, b))
            self.table.setCellWidget(row, ROLE_COLUMN, box)
            self.role_boxes[user["id"]] = box
        self._apply_filter()

    def shown_user_ids(self) -> list[int]:
        """The ids of the users whose rows are showing, top to bottom."""
        return [
            user["id"]
            for row, user in enumerate(self.viewmodel.users)
            if row < self.table.rowCount() and not self.table.isRowHidden(row)
        ]

    def _apply_filter(self) -> None:
        """Hide the rows that don't match the search and role filter, and count."""
        users = self.viewmodel.users
        text, role = self.search_input.text(), self.role_filter.currentData()
        shown = 0
        for row, user in enumerate(users[: self.table.rowCount()]):
            match = user_matches(user, text, role)
            self.table.setRowHidden(row, not match)
            shown += match
        counts = role_counts(users)
        if shown != len(users):
            counts = f"Showing {shown} of {counts}"
        self.count_label.setText(counts if users else "")

    def _role_picked(self, user_id: int, box: QComboBox) -> None:
        """A drop-down changed: confirm, then save, or put it back."""
        user = next(u for u in self.viewmodel.users if u["id"] == user_id)
        new_role = box.currentData()
        if new_role == user["role"]:
            return
        question = (
            f"Change {user['name']} from {ROLE_DISPLAY_NAMES[user['role']]} "
            f"to {ROLE_DISPLAY_NAMES[new_role]}?"
        )
        if self.confirm("Change role", question):
            self.viewmodel.set_role(user_id, new_role)
        else:
            box.setCurrentIndex(ALL_ROLES.index(user["role"]))

    def _set_busy(self, busy: bool) -> None:
        """Disable the drop-downs and Refresh while a request is in flight."""
        self.refresh_button.setEnabled(not busy)
        for user_id, box in self.role_boxes.items():
            box.setEnabled(not busy and user_id != self.viewmodel.my_id)

    #: Set by the home screen when its offline banner already reports
    #: "can't reach the server", so this screen doesn't say it a second time.
    connection_errors_shown_elsewhere = False

    def _show_error(self, message: str) -> None:
        """Show an error, unless it is a connection error the offline banner already shows."""
        if self.connection_errors_shown_elsewhere and is_connection_error(message):
            message = ""
        self.error_label.show_message(message)
