"""The Projects screen (context.md goals #4-#6, and the Gantt chart).

Top: which team. Left: the team's projects, and -- for the team's lead or an
admin -- creating, renaming, completing and deleting them, and choosing each
project's own lead. A project's lead may rename, complete and reopen that one
project (and delete its tasks and subtasks). Right, for the
chosen project, three tabs:

* **Tasks**: the task list -- searchable, filterable by status, sortable by
  any column, with overdue and due-soon deadlines marked, a Done tick box on
  each row, and a quick-add box -- and an editor for the chosen (or a new) task:
  title, description, who it's assigned to, start and due dates, status, its
  completion slider (linked to the status: 0 % to do, 1-99 % in progress,
  100 % done), the tasks it waits on, and its subtasks (tick them off as
  they're done, and give each one an assignee and dates).
* **Gantt**: the project's timeline (``client.views.gantt_chart``). Clicking a
  bar opens that task on the Tasks tab.
* **Files**: the project's documents, on this computer and the server, with
  every saved version (``client.views.project_files_panel``). Each task has a
  folder; "Open task folder" in the task editor opens it.

Under the project's name, a bar shows its completion: done tasks / all tasks.

Actions you can't take are hidden, not just disabled (see
``client.viewmodels.permissions``); the server enforces the rules anyway.
Deleting asks first. The editor is not overwritten by the automatic refresh
while you are typing in it.

Shortcuts: F5 refreshes, Ctrl+N starts a new task, Ctrl+F searches the tasks.
"""

from collections.abc import Callable
from datetime import date, datetime, time, timedelta

from PySide6.QtCore import QDate, QSettings, Qt, QTime
from PySide6.QtGui import QBrush, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from client.api_client import is_connection_error
from client.viewmodels import permissions
from client.viewmodels.project_files_viewmodel import ProjectFilesViewModel
from client.viewmodels.projects_viewmodel import (
    MAX_PROJECT_NAME_LENGTH,
    MAX_TITLE_LENGTH,
    STATUS_LABELS,
    ProjectsViewModel,
)
from client.views.gantt_chart import GanttChart, parse_day
from client.views.project_files_panel import ProjectFilesPanel
from client.views.teams_view import ask_yes_no
from client.views.time_text import due_day, due_moment, is_past_due, show_due, zone_name
from client.views.widgets import (
    ERROR_RED_ON_DARK,
    ERROR_RED_ON_LIGHT,
    ElidedLabel,
    ErrorLabel,
    is_dark,
)
from shared.date_rules import DEFAULT_DUE_TIME, EARLIEST_TASK_DATE, LATEST_TASK_DATE
from shared.statuses import TaskStatus, percent_for_status, status_for_percent

ID_ROLE = Qt.ItemDataRole.UserRole
#: A subtask item's bare title (its text also shows the assignee and dates).
TITLE_ROLE = Qt.ItemDataRole.UserRole + 1

#: Task list columns.
TASK_COLUMNS = ("Title", "Assigned to", "Start", "Due", "Status", "Subtasks", "Progress")
(
    TITLE_COLUMN,
    ASSIGNEE_COLUMN,
    START_COLUMN,
    DUE_COLUMN,
    STATUS_COLUMN,
    SUBTASKS_COLUMN,
    PROGRESS_COLUMN,
) = range(7)

#: A deadline this many days away or fewer is "due soon" (the Dashboard's week).
DUE_SOON_DAYS = 7

#: The task list's filter choices: (what the list shows, its key).
TASK_FILTERS = (
    ("All tasks", "all"),
    ("Not done", "open"),
    ("To do", "todo"),
    ("In progress", "in_progress"),
    ("Done", "done"),
    ("Overdue", "overdue"),
    ("Due soon", "due_soon"),
    ("Unassigned", "unassigned"),
)

#: Work order for sorting by status.
STATUS_ORDER = {"todo": 0, "in_progress": 1, "done": 2}


def deadline_state(task: dict, now: datetime, today: date) -> str | None:
    """ "overdue", "due_soon" or None. A finished task is neither."""
    if task["status"] == "done":
        return None
    if is_past_due(task, now, today):
        return "overdue"
    day = due_day(task)
    if day is not None and day <= today + timedelta(days=DUE_SOON_DAYS):
        return "due_soon"
    return None


def matches_search(task: dict, text: str) -> bool:
    """Every word of ``text`` is in the task's title, description or assignee
    (ignoring case). Empty text matches everything."""
    haystack = " ".join(
        (
            task["title"],
            task.get("description") or "",
            task["assignee"]["name"] if task["assignee"] else "",
        )
    ).casefold()
    return all(word in haystack for word in text.casefold().split())


def passes_filter(task: dict, key: str, now: datetime, today: date) -> bool:
    """Whether ``task`` belongs in the list under the filter ``key`` (see TASK_FILTERS)."""
    if key == "all":
        return True
    if key == "open":
        return task["status"] != "done"
    if key in STATUS_ORDER:
        return task["status"] == key
    if key == "unassigned":
        return task["assignee"] is None and task["status"] != "done"
    return deadline_state(task, now, today) == key


def sort_key(task: dict, column: int) -> tuple:
    """How a task sorts by ``column``. Blank values (no assignee, no dates, no
    subtasks) go last when sorting up; ties keep the server's order."""
    if column == TITLE_COLUMN:
        return (task["title"].casefold(),)
    if column == ASSIGNEE_COLUMN:
        name = task["assignee"]["name"].casefold() if task["assignee"] else ""
        return (task["assignee"] is None, name)
    if column == START_COLUMN:
        return (task["start_date"] is None, task["start_date"] or "")
    if column == DUE_COLUMN:
        moment, day = due_moment(task), due_day(task)
        return (day is None, day or date.min, moment.isoformat() if moment else "")
    if column == STATUS_COLUMN:
        return (STATUS_ORDER.get(task["status"], 9),)
    if column == PROGRESS_COLUMN:
        return (task_percent(task),)
    total = task["subtasks_total"]
    return (total == 0, task["subtasks_done"] / total if total else 0.0)


#: The editor holds a brand-new task, not one from the list.
NEW_TASK = "new"


def show_date(value: str | None) -> str:
    """An API date for display ("Nov 02, 2026"), or "" when unset."""
    day = parse_day(value)
    return day.strftime("%b %d, %Y") if day else ""


def is_my_work(task: dict, my_id: int | None) -> bool:
    """True if the task, or any of its subtasks, is assigned to ``my_id``."""
    if my_id is None:
        return False
    if task["assignee"] and task["assignee"]["id"] == my_id:
        return True
    # ``get``: a server from before this field existed sends none.
    return my_id in task.get("subtask_assignee_ids", [])


def subtask_label(subtask: dict) -> str:
    """A subtask's line in the list: its title, then who has it and when, if set."""
    details = []
    if subtask["status"] == "in_progress":
        details.append("in progress")
    if subtask["assignee"]:
        details.append(subtask["assignee"]["name"])
    start, due = parse_day(subtask["start_date"]), show_due(subtask, year=False)
    if start and due:
        details.append(f"{start:%b %d} - {due}")
    elif due:
        details.append(f"due {due}")
    elif start:
        details.append(f"from {start:%b %d}")
    return subtask["title"] + (f"  ({', '.join(details)})" if details else "")


def task_percent(task: dict) -> int:
    """A task's completion slider. A server from before the slider sends none,
    so fall back to what its status means."""
    if "percent_complete" in task:
        return task["percent_complete"]
    return percent_for_status(TaskStatus(task["status"]), 0)


def project_progress_text(project: dict) -> str:
    """The completion bar's words, e.g. "3 of 8 tasks complete (37.5%)"."""
    counts = project["tasks"]
    percent = project.get("percent_complete", 0.0)
    return f"{counts['done']} of {counts['total']} tasks complete ({percent:g}%)"


def _qdate(value: date) -> QDate:
    """A ``date`` as a ``QDate``."""
    return QDate(value.year, value.month, value.day)


def _qtime(value: time) -> QTime:
    """A ``time`` as a ``QTime`` (to the minute)."""
    return QTime(value.hour, value.minute)


class OptionalDateEdit(QWidget):
    """A date that may be left unset: a checkbox, then a date picker it enables.

    With ``with_time`` (deadlines) there is also a time picker, starting at
    11:59 PM, and the name of this computer's time zone: the deadline is that
    moment here, and teammates elsewhere see it in their own time.
    """

    def __init__(
        self, label: str, parent: QWidget | None = None, *, with_time: bool = False
    ) -> None:
        super().__init__(parent)
        self.check = QCheckBox(label)
        self.edit = QDateEdit()
        self.edit.setCalendarPopup(True)
        self.edit.setDisplayFormat("MMM d, yyyy")
        # The same range the server accepts, so no stored date is ever clamped.
        self.edit.setDateRange(_qdate(EARLIEST_TASK_DATE), _qdate(LATEST_TASK_DATE))
        self.edit.setDate(QDate.currentDate())
        self.edit.setEnabled(False)
        self.check.toggled.connect(self.edit.setEnabled)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.check)
        layout.addWidget(self.edit, stretch=1)

        self.time_edit: QTimeEdit | None = None
        self.zone_label: QLabel | None = None
        if with_time:
            self.time_edit = QTimeEdit(_qtime(DEFAULT_DUE_TIME))
            self.time_edit.setDisplayFormat("h:mm AP")
            self.time_edit.setEnabled(False)
            self.check.toggled.connect(self.time_edit.setEnabled)
            self.zone_label = QLabel()
            self.zone_label.setProperty("muted", True)
            layout.addWidget(self.time_edit)
            layout.addWidget(self.zone_label)
            self._show_zone()
            self.edit.dateChanged.connect(lambda *_: self._show_zone())

    def value(self) -> date | None:
        """The chosen date, or None when the box is unticked."""
        if not self.check.isChecked():
            return None
        return self.edit.date().toPython()

    def moment(self) -> datetime | None:
        """The chosen date and time in this computer's zone (time-zone aware), or
        None when unticked. Without a time picker, 11:59 PM that day."""
        day = self.value()
        if day is None:
            return None
        chosen = self.time_edit.time().toPython() if self.time_edit else DEFAULT_DUE_TIME
        # astimezone() attaches this computer's offset for that date (summer or winter).
        return datetime.combine(day, chosen.replace(second=0, microsecond=0)).astimezone()

    def set_value(self, value: date | None) -> None:
        """Show ``value``, or untick the box for None (keeping today in the picker).
        The time goes back to 11:59 PM."""
        self.check.setChecked(value is not None)
        self.edit.setDate(_qdate(value) if value else QDate.currentDate())
        if self.time_edit is not None:
            self.time_edit.setTime(_qtime(DEFAULT_DUE_TIME))

    def set_moment(self, value: datetime | None) -> None:
        """Show an exact deadline in this computer's zone (date and time)."""
        if value is None:
            self.set_value(None)
            return
        here = value.astimezone()
        self.set_value(here.date())
        if self.time_edit is not None:
            self.time_edit.setTime(_qtime(here.time()))

    def _show_zone(self) -> None:
        """Name the zone for the picked date (it can differ between summer and winter)."""
        if self.zone_label is not None:
            noon = datetime.combine(self.edit.date().toPython(), time(12, 0)).astimezone()
            self.zone_label.setText(zone_name(noon))


class ProjectsView(QWidget):
    """The Projects tab. Display only; ProjectsViewModel holds the logic."""

    def __init__(
        self,
        viewmodel: ProjectsViewModel,
        parent: QWidget | None = None,
        files_settings: QSettings | None = None,
    ) -> None:
        super().__init__(parent)
        self.viewmodel = viewmodel
        #: The Files tab's own view model (where this server's files go is a setting).
        self.files_viewmodel = ProjectFilesViewModel(
            viewmodel.session, settings=files_settings, parent=self
        )
        #: Asks the user to confirm a destructive action. Replaced in tests.
        self.confirm: Callable[[str, str], bool] = lambda title, question: ask_yes_no(
            self, title, question
        )
        self._filling = False
        #: Which task the editor holds: a task id, NEW_TASK, or None (nothing yet).
        self._form_task: int | str | None = None
        #: The user has changed the editor since it was last filled.
        self._form_dirty = False
        #: The assignee of the task last loaded into the editor.
        self._pending_assignee: int | None = None
        #: The project whose name is in the rename box.
        self._shown_project_id: int | None = None
        #: The current time, time-zone aware. Replaced in tests.
        self.clock: Callable[[], datetime] = lambda: datetime.now().astimezone()
        #: The column the task list is sorted by (None: the server's order), and
        #: whether it is sorted down.
        self._sort_column: int | None = None
        self._sort_descending = False

        # ------------------------------------------------------- top: team
        self.team_combo = QComboBox()
        self.team_combo.setMinimumWidth(200)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setToolTip("Refresh (F5)")
        top = QHBoxLayout()
        top.addWidget(QLabel("Team:"))
        top.addWidget(self.team_combo)
        top.addStretch()
        top.addWidget(self.refresh_button)

        # ------------------------------------------------- left: projects
        self.projects_list = QListWidget()
        self.new_project_input = QLineEdit()
        self.new_project_input.setPlaceholderText("New project name")
        self.new_project_input.setMaxLength(MAX_PROJECT_NAME_LENGTH)
        self.create_project_button = QPushButton("Create")
        self.rename_project_input = QLineEdit()
        self.rename_project_input.setMaxLength(MAX_PROJECT_NAME_LENGTH)
        self.rename_project_button = QPushButton("Rename")
        self.complete_project_button = QPushButton("Mark completed")
        self.delete_project_button = QPushButton("Delete project")
        #: Choosing a person here saves it straight away (no separate button).
        self.project_lead_label = QLabel("Project lead")
        self.project_lead_combo = QComboBox()

        create_row = QHBoxLayout()
        create_row.addWidget(self.new_project_input)
        create_row.addWidget(self.create_project_button)
        rename_row = QHBoxLayout()
        rename_row.addWidget(self.rename_project_input)
        rename_row.addWidget(self.rename_project_button)

        lead_row = QHBoxLayout()
        lead_row.addWidget(self.project_lead_label)
        lead_row.addWidget(self.project_lead_combo, stretch=1)

        #: The team's lead or an admin sees all of these; the chosen project's
        #: own lead sees renaming and completing (``_apply_permissions``).
        self.project_manage_panel = QWidget()
        manage = QVBoxLayout(self.project_manage_panel)
        manage.setContentsMargins(0, 0, 0, 0)
        manage.addLayout(create_row)
        manage.addLayout(rename_row)
        manage.addWidget(self.complete_project_button)
        manage.addLayout(lead_row)
        manage.addWidget(self.delete_project_button)

        left_panel = QWidget()
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(0, 0, 0, 0)
        left.addWidget(QLabel("Projects"))
        left.addWidget(self.projects_list)
        left.addWidget(self.project_manage_panel)

        # ------------------------------------------------ right: project
        self.empty_label = QLabel()
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.project_title = ElidedLabel()
        self.project_title.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.project_summary = QLabel()
        #: Project completion: done tasks / all tasks. Tenths of a percent, so
        #: 37.5 % fills exactly that far.
        self.project_progress = QProgressBar()
        self.project_progress.setRange(0, 1000)
        self.project_progress.setTextVisible(True)
        #: Shown for a completed project, whose work is read-only.
        self.read_only_label = QLabel()
        self.read_only_label.setWordWrap(True)
        self.read_only_label.setStyleSheet("font-weight: 600;")

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_tasks_tab(), "Tasks")
        self.tabs.addTab(self._build_gantt_tab(), "Gantt")
        self.files_panel = ProjectFilesPanel(self.files_viewmodel)
        self.tabs.addTab(self.files_panel, "Files")

        self.project_panel = QWidget()
        project_layout = QVBoxLayout(self.project_panel)
        project_layout.setContentsMargins(0, 0, 0, 0)
        project_layout.addWidget(self.project_title)
        project_layout.addWidget(self.project_summary)
        project_layout.addWidget(self.project_progress)
        project_layout.addWidget(self.read_only_label)
        project_layout.addWidget(self.tabs, stretch=1)

        right_panel = QWidget()
        right = QVBoxLayout(right_panel)
        right.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.empty_label)
        right.addWidget(self.project_panel, stretch=1)

        splitter = QSplitter()
        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([240, 960])

        self.error_label = ErrorLabel()
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(splitter, stretch=1)
        layout.addWidget(self.error_label)

        self._buttons = [
            self.refresh_button,
            self.create_project_button,
            self.rename_project_button,
            self.complete_project_button,
            self.delete_project_button,
            self.new_task_button,
            self.save_task_button,
            self.delete_task_button,
            self.add_dependency_button,
            self.remove_dependency_button,
            self.add_subtask_button,
            self.delete_subtask_button,
            self.save_subtask_button,
        ]

        # ------------------------------------------------------- wiring
        self.team_combo.currentIndexChanged.connect(self._on_team_chosen)
        self.refresh_button.clicked.connect(viewmodel.refresh)
        self.projects_list.currentItemChanged.connect(self._on_project_clicked)
        self.create_project_button.clicked.connect(self._create_project)
        self.new_project_input.returnPressed.connect(self._create_project)
        self.rename_project_button.clicked.connect(self._rename_project)
        self.rename_project_input.returnPressed.connect(self._rename_project)
        self.complete_project_button.clicked.connect(self._toggle_project_completed)
        self.delete_project_button.clicked.connect(self._delete_project)
        self.project_lead_combo.activated.connect(self._on_project_lead_chosen)

        self.tasks_table.itemSelectionChanged.connect(self._on_task_clicked)
        self.tasks_table.itemChanged.connect(self._on_task_ticked)
        self.tasks_table.horizontalHeader().sortIndicatorChanged.connect(self._on_sort_changed)
        self.new_task_button.clicked.connect(self._start_new_task)
        self.only_mine_check.toggled.connect(self._on_only_mine_toggled)
        self.task_search_input.textChanged.connect(self._on_only_mine_toggled)
        self.task_filter_combo.currentIndexChanged.connect(self._on_only_mine_toggled)
        self.quick_add_input.returnPressed.connect(self._quick_add_task)
        self.assign_me_button.clicked.connect(lambda: self._assign_to_me(self.assignee_combo))
        self.subtask_assign_me_button.clicked.connect(
            lambda: self._assign_to_me(self.subtask_assignee_combo)
        )

        context = Qt.ShortcutContext.WidgetWithChildrenShortcut
        for keys, action in (
            (QKeySequence(Qt.Key.Key_F5), viewmodel.refresh),
            (QKeySequence(QKeySequence.StandardKey.New), self._new_task_shortcut),
            (QKeySequence(QKeySequence.StandardKey.Find), self._search_shortcut),
        ):
            shortcut = QShortcut(keys, self)
            shortcut.setContext(context)
            shortcut.activated.connect(action)
        self.save_task_button.clicked.connect(self._save_task)
        self.delete_task_button.clicked.connect(self._delete_task)
        self.open_task_folder_button.clicked.connect(self._open_task_folder)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.add_dependency_button.clicked.connect(self._add_dependency)
        self.remove_dependency_button.clicked.connect(self._remove_dependency)
        self.add_subtask_button.clicked.connect(self._add_subtask)
        self.subtask_input.returnPressed.connect(self._add_subtask)
        self.delete_subtask_button.clicked.connect(self._delete_subtask)
        self.subtasks_list.itemChanged.connect(self._on_subtask_ticked)
        self.subtasks_list.currentItemChanged.connect(self._on_subtask_selected)
        self.save_subtask_button.clicked.connect(self._save_subtask)
        for signal in (
            self.subtask_title_input.textEdited,
            self.subtask_status_combo.currentIndexChanged,
            self.subtask_assignee_combo.currentIndexChanged,
            self.subtask_start_input.check.toggled,
            self.subtask_start_input.edit.dateChanged,
            self.subtask_due_input.check.toggled,
            self.subtask_due_input.edit.dateChanged,
            self.subtask_due_input.time_edit.timeChanged,
        ):
            signal.connect(self._mark_subtask_dirty)
        for signal in (
            self.title_input.textEdited,
            self.description_input.textChanged,
            self.assignee_combo.currentIndexChanged,
            self.status_combo.currentIndexChanged,
            self.progress_spin.valueChanged,
            self.start_input.check.toggled,
            self.start_input.edit.dateChanged,
            self.due_input.check.toggled,
            self.due_input.edit.dateChanged,
            self.due_input.time_edit.timeChanged,
        ):
            signal.connect(self._mark_dirty)
        # The slider, its number box and the status stay in step (shared/statuses.py).
        self.progress_slider.valueChanged.connect(self.progress_spin.setValue)
        self.progress_spin.valueChanged.connect(self.progress_slider.setValue)
        self.progress_spin.valueChanged.connect(self._on_progress_moved)
        self.status_combo.currentIndexChanged.connect(self._on_status_chosen)

        self.zoom_in_button.clicked.connect(lambda: self.gantt_chart.zoom(1))
        self.zoom_out_button.clicked.connect(lambda: self.gantt_chart.zoom(-1))
        self.gantt_chart.task_clicked.connect(self._open_task_from_chart)

        viewmodel.save_conflicted.connect(self._keep_unsaved_edits)
        viewmodel.changed.connect(self._render)
        viewmodel.me_changed.connect(lambda _me: self._apply_permissions())
        viewmodel.busy_changed.connect(self._set_busy)
        viewmodel.error_changed.connect(self._show_error)

        self._render()

    # ------------------------------------------------------- tab builders

    def _build_tasks_tab(self) -> QWidget:
        """The task list beside the editor for one task."""
        self.tasks_table = QTableWidget(0, len(TASK_COLUMNS))
        self.tasks_table.setHorizontalHeaderLabels(TASK_COLUMNS)
        self.tasks_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tasks_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tasks_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tasks_table.verticalHeader().setVisible(False)
        self.tasks_table.setAlternatingRowColors(True)
        header = self.tasks_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(TASK_COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        # Click a column heading to sort by it; click again to reverse.
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        header.setToolTip("Click a heading to sort by it; click again to reverse")

        #: Type a title and press Enter to add a task without the editor.
        self.quick_add_input = QLineEdit()
        self.quick_add_input.setPlaceholderText("Quick add: type a task title and press Enter")
        self.quick_add_input.setMaxLength(MAX_TITLE_LENGTH)
        self.quick_add_input.setClearButtonEnabled(True)

        self.task_search_input = QLineEdit()
        self.task_search_input.setPlaceholderText("Search tasks (Ctrl+F)")
        self.task_search_input.setClearButtonEnabled(True)
        self.task_filter_combo = QComboBox()
        for label, key in TASK_FILTERS:
            self.task_filter_combo.addItem(label, key)
        #: Show only tasks assigned to you, or with subtasks assigned to you.
        self.only_mine_check = QCheckBox("Only my work")
        filter_row = QHBoxLayout()
        filter_row.addWidget(self.task_search_input, stretch=1)
        filter_row.addWidget(self.task_filter_combo)
        filter_row.addWidget(self.only_mine_check)

        self.new_task_button = QPushButton("New task")
        self.new_task_button.setToolTip("New task (Ctrl+N)")
        #: "Showing 3 of 10 tasks", and what the marks in the list mean.
        self.task_count_label = QLabel()
        self.task_count_label.setProperty("muted", True)
        list_buttons = QHBoxLayout()
        list_buttons.addWidget(self.new_task_button)
        list_buttons.addStretch()
        list_buttons.addWidget(self.task_count_label)

        list_panel = QWidget()
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.addWidget(self.quick_add_input)
        list_layout.addLayout(filter_row)
        list_layout.addWidget(self.tasks_table)
        list_layout.addLayout(list_buttons)

        # The editor.
        self.editor_box = QGroupBox("New task")
        self.title_input = QLineEdit()
        self.title_input.setMaxLength(MAX_TITLE_LENGTH)
        self.description_input = QPlainTextEdit()
        self.description_input.setFixedHeight(64)
        self.assignee_combo = QComboBox()
        self.start_input = OptionalDateEdit("Start")
        self.due_input = OptionalDateEdit("Due", with_time=True)
        self.status_combo = QComboBox()
        for value, label in STATUS_LABELS.items():
            self.status_combo.addItem(label, value)
        # The completion slider, with a box for typing an exact percentage.
        self.progress_slider = QSlider(Qt.Orientation.Horizontal)
        self.progress_slider.setRange(0, 100)
        self.progress_slider.setPageStep(10)
        self.progress_spin = QSpinBox()
        self.progress_spin.setRange(0, 100)
        self.progress_spin.setSuffix("%")
        progress_row = QHBoxLayout()
        progress_row.addWidget(self.progress_slider, stretch=1)
        progress_row.addWidget(self.progress_spin)
        self.save_task_button = QPushButton("Create task")
        self.delete_task_button = QPushButton("Delete task")
        self.open_task_folder_button = QPushButton("Open task folder")
        self.open_task_folder_button.setToolTip(
            "This task's folder in the project's files on this computer"
        )

        form = QFormLayout()
        form.addRow("Title", self.title_input)
        form.addRow("Description", self.description_input)
        self.assign_me_button = QPushButton("Assign to me")
        assignee_row = QHBoxLayout()
        assignee_row.addWidget(self.assignee_combo, stretch=1)
        assignee_row.addWidget(self.assign_me_button)
        form.addRow("Assigned to", assignee_row)
        form.addRow("Dates", self.start_input)
        form.addRow("", self.due_input)
        form.addRow("Status", self.status_combo)
        form.addRow("Progress", progress_row)
        task_buttons = QHBoxLayout()
        task_buttons.addWidget(self.save_task_button)
        task_buttons.addStretch()
        task_buttons.addWidget(self.open_task_folder_button)
        task_buttons.addWidget(self.delete_task_button)

        # Waits on (dependencies).
        self.dependencies_list = QListWidget()
        self.dependencies_list.setMaximumHeight(80)
        self.dependency_combo = QComboBox()
        self.add_dependency_button = QPushButton("Add")
        self.remove_dependency_button = QPushButton("Remove selected")
        dependency_row = QHBoxLayout()
        dependency_row.addWidget(self.dependency_combo, stretch=1)
        dependency_row.addWidget(self.add_dependency_button)

        # Subtasks.
        self.subtasks_list = QListWidget()
        self.subtasks_list.setMaximumHeight(110)
        self.subtask_input = QLineEdit()
        self.subtask_input.setPlaceholderText("New subtask")
        self.subtask_input.setMaxLength(MAX_TITLE_LENGTH)
        self.add_subtask_button = QPushButton("Add")
        self.delete_subtask_button = QPushButton("Delete selected")
        subtask_row = QHBoxLayout()
        subtask_row.addWidget(self.subtask_input, stretch=1)
        subtask_row.addWidget(self.add_subtask_button)

        # The selected subtask's title, status, assignee and dates (goals 4-6).
        self.subtask_title_input = QLineEdit()
        self.subtask_title_input.setMaxLength(MAX_TITLE_LENGTH)
        self.subtask_status_combo = QComboBox()
        for value, label in STATUS_LABELS.items():
            self.subtask_status_combo.addItem(label, value)
        self.subtask_assignee_combo = QComboBox()
        self.subtask_start_input = OptionalDateEdit("Start")
        self.subtask_due_input = OptionalDateEdit("Due", with_time=True)
        self.save_subtask_button = QPushButton("Save subtask")
        self.subtask_editor = QGroupBox("Selected subtask")
        subtask_form = QFormLayout(self.subtask_editor)
        subtask_form.addRow("Title", self.subtask_title_input)
        subtask_form.addRow("Status", self.subtask_status_combo)
        self.subtask_assign_me_button = QPushButton("Assign to me")
        subtask_assignee_row = QHBoxLayout()
        subtask_assignee_row.addWidget(self.subtask_assignee_combo, stretch=1)
        subtask_assignee_row.addWidget(self.subtask_assign_me_button)
        subtask_form.addRow("Assigned to", subtask_assignee_row)
        subtask_form.addRow("Dates", self.subtask_start_input)
        subtask_form.addRow("", self.subtask_due_input)
        subtask_form.addRow("", self.save_subtask_button)
        #: Which subtask the small editor holds, and whether the user has changed it.
        self._subtask_form_id: int | None = None
        self._subtask_dirty = False

        #: Dependencies and subtasks need a saved task.
        self.saved_task_panel = QWidget()
        saved = QVBoxLayout(self.saved_task_panel)
        saved.setContentsMargins(0, 0, 0, 0)
        waits_label = QLabel("Waits on (can't start until these are done)")
        waits_label.setWordWrap(True)
        saved.addWidget(waits_label)
        saved.addWidget(self.dependencies_list)
        saved.addLayout(dependency_row)
        saved.addWidget(self.remove_dependency_button, alignment=Qt.AlignmentFlag.AlignLeft)
        saved.addWidget(QLabel("Subtasks (tick when done)"))
        saved.addWidget(self.subtasks_list)
        saved.addLayout(subtask_row)
        saved.addWidget(self.delete_subtask_button, alignment=Qt.AlignmentFlag.AlignLeft)
        saved.addWidget(self.subtask_editor)

        editor = QVBoxLayout(self.editor_box)
        editor.addLayout(form)
        editor.addLayout(task_buttons)
        editor.addWidget(self.saved_task_panel)
        editor.addStretch()

        editor_scroll = QScrollArea()
        editor_scroll.setWidgetResizable(True)
        editor_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        editor_scroll.setMinimumWidth(360)
        editor_scroll.setWidget(self.editor_box)

        splitter = QSplitter()
        splitter.addWidget(list_panel)
        splitter.addWidget(editor_scroll)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([560, 400])
        return splitter

    def _build_gantt_tab(self) -> QWidget:
        """The chart in a scroll area, with zoom buttons, a legend and the unscheduled list."""
        self.gantt_chart = GanttChart()
        self.zoom_in_button = QPushButton("Zoom in")
        self.zoom_out_button = QPushButton("Zoom out")
        legend = QLabel(
            "Grey: to do   Blue: in progress   Green: done   "
            "Red outline: overdue   Dashed: only one date set   "
            "Red arrow: starts before what it waits on ends"
        )
        legend.setWordWrap(True)
        legend.setProperty("muted", True)
        controls = QHBoxLayout()
        controls.addWidget(self.zoom_out_button)
        controls.addWidget(self.zoom_in_button)
        controls.addWidget(legend, stretch=1)

        scroll = QScrollArea()
        scroll.setWidget(self.gantt_chart)
        scroll.setWidgetResizable(False)

        self.unscheduled_label = QLabel()
        self.unscheduled_label.setWordWrap(True)
        self.unscheduled_label.setTextFormat(Qt.TextFormat.PlainText)

        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.addLayout(controls)
        layout.addWidget(scroll, stretch=1)
        layout.addWidget(self.unscheduled_label)
        return panel

    # ------------------------------------------------------------- render

    def _render(self) -> None:
        """Show everything the view model holds."""
        vm = self.viewmodel
        self._filling = True  # refilling widgets must not count as the user acting
        try:
            self._fill_teams()
            self._fill_projects()
            self._fill_project()
            self._fill_tasks()
            self._fill_editor()
            self.gantt_chart.set_chart(vm.gantt)
            self.gantt_chart.adjustSize()
            self._fill_unscheduled()
        finally:
            self._filling = False
        self._apply_permissions()
        self.files_viewmodel.set_project(vm.project)
        if self.tabs.currentWidget() is self.files_panel and not self.files_viewmodel.busy:
            self.files_viewmodel.refresh()

    def _fill_teams(self) -> None:
        """The team picker, with the chosen team selected."""
        vm = self.viewmodel
        self.team_combo.clear()
        for team in vm.teams:
            self.team_combo.addItem(team["name"], team["id"])
            if team["id"] == vm.team_id:
                self.team_combo.setCurrentIndex(self.team_combo.count() - 1)

    def _fill_projects(self) -> None:
        """The project list: name, how many tasks are done, and completed ones marked."""
        vm = self.viewmodel
        self.projects_list.clear()
        for project in vm.projects:
            counts = project["tasks"]
            text = f"{project['name']}  ({counts['done']}/{counts['total']} done"
            if "percent_complete" in project:
                text += f" · {project['percent_complete']:.0f}%"
            text += ")"
            if project["status"] == "completed":
                text += "  [completed]"
            item = QListWidgetItem(text)
            item.setData(ID_ROLE, project["id"])
            self.projects_list.addItem(item)
            if project["id"] == vm.project_id:
                self.projects_list.setCurrentItem(item)

    def _fill_project(self) -> None:
        """The chosen project's heading, or the empty message."""
        vm = self.viewmodel
        project = vm.project
        self.project_panel.setVisible(project is not None)
        self.empty_label.setVisible(project is None)
        if not vm.loaded:
            self.empty_label.setText("Loading your projects…")
        elif not vm.teams:
            self.empty_label.setText("You're not on any teams yet. Join a team on the Teams tab.")
        elif project is None:
            can_create = vm.team is not None and permissions.can_manage_projects(vm.me, vm.team)
            self.empty_label.setText(
                "This team has no projects yet."
                + (
                    " Create one on the left."
                    if can_create
                    else " Ask the team lead to create one."
                )
            )
        if project is None:
            return
        self.project_title.set_full_text(project["name"])
        counts = project["tasks"]
        overdue = sum(1 for row in (vm.gantt or {}).get("rows", []) if row["overdue"])
        summary = (
            f"{counts['total']} tasks: {counts['todo']} to do, "
            f"{counts['in_progress']} in progress, {counts['done']} done"
        )
        if overdue:
            summary += f"  -  {overdue} overdue"
        if project["status"] == "completed":
            summary += "  -  project completed"
        if project.get("lead"):
            summary += f"  -  led by {project['lead']['name']}"
        self.project_summary.setText(summary)
        self.project_progress.setValue(round(project.get("percent_complete", 0.0) * 10))
        self.project_progress.setFormat(project_progress_text(project))
        # Auto-refresh must not wipe out a new name the user is typing.
        if project["id"] != self._shown_project_id or not self.rename_project_input.isModified():
            self.rename_project_input.setText(project["name"])
        self._shown_project_id = project["id"]
        self.complete_project_button.setText(
            "Reopen project" if project["status"] == "completed" else "Mark completed"
        )
        self._fill_project_lead(project)

    def _fill_project_lead(self, project: dict) -> None:
        """The project-lead picker: "No project lead" and the team's members."""
        self.project_lead_combo.clear()
        self.project_lead_combo.addItem("No project lead", None)
        team = self.viewmodel.team
        for member in team["members"] if team else []:
            self.project_lead_combo.addItem(member["name"], member["id"])
        lead_id = project["lead"]["id"] if project.get("lead") else None
        self.project_lead_combo.setCurrentIndex(max(0, self.project_lead_combo.findData(lead_id)))

    def _fill_tasks(self) -> None:
        """The task table, with the open task selected.

        The fit-to-contents columns are switched off while the cells go in and
        fitted once at the end. Left on, Qt re-measures every row after each
        cell, which made the redraw grow with the square of the task count
        (found by stress testing: 400 tasks froze the window for 12 s on every
        automatic refresh).
        """
        vm = self.viewmodel
        tasks = self.shown_tasks()
        table = self.tasks_table
        header = table.horizontalHeader()
        table.setUpdatesEnabled(False)
        for column in range(1, len(TASK_COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        try:
            self._fill_task_rows(tasks)
        finally:
            for column in range(1, len(TASK_COLUMNS)):
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
            table.setUpdatesEnabled(True)
        table.clearSelection()
        if vm.task_id is not None:
            for row, task in enumerate(tasks):
                if task["id"] == vm.task_id:
                    table.selectRow(row)

    def shown_tasks(self) -> list[dict]:
        """The tasks the table shows, in the order it shows them: those that
        match the search, the filter and "Only my work", sorted by the chosen
        column (or in the server's order)."""
        now = self.clock()
        today = now.date()
        my_id = self.viewmodel.me.get("id")
        only_mine = self.only_mine_check.isChecked()
        text = self.task_search_input.text()
        key = self.task_filter_combo.currentData() or "all"
        tasks = [
            task
            for task in self.viewmodel.tasks
            if (not only_mine or is_my_work(task, my_id))
            and matches_search(task, text)
            and passes_filter(task, key, now, today)
        ]
        if self._sort_column is not None:
            column = self._sort_column
            tasks.sort(key=lambda task: sort_key(task, column), reverse=self._sort_descending)
        return tasks

    def _fill_task_rows(self, tasks: list[dict]) -> None:
        """Put one row per task into the table: a Done tick box on the title
        (unless the project is completed), and overdue or due-soon deadlines
        marked in words as well as colour."""
        self.tasks_table.setRowCount(len(tasks))
        my_id = self.viewmodel.me.get("id")
        now = self.clock()
        today = now.date()
        tickable = not self.read_only
        red = QBrush(QColor(ERROR_RED_ON_DARK if is_dark(self) else ERROR_RED_ON_LIGHT))
        marks = {"overdue": "Overdue", "due_soon": "Due soon"}
        for row, task in enumerate(tasks):
            assignee = task["assignee"]["name"] if task["assignee"] else "—"
            task_is_mine = task["assignee"] is not None and task["assignee"]["id"] == my_id
            if not task_is_mine and is_my_work(task, my_id):
                assignee += " (your subtasks)"
            subtasks = (
                f"{task['subtasks_done']}/{task['subtasks_total']}"
                if task["subtasks_total"]
                else ""
            )
            cells = (
                task["title"],
                assignee,
                show_date(task["start_date"]),
                show_due(task),
                STATUS_LABELS.get(task["status"], task["status"]),
                subtasks,
                f"{task_percent(task)}%",
            )
            state = deadline_state(task, now, today)
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(ID_ROLE, task["id"])
                # Only the title of a project that's still open has a Done box.
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                if column == TITLE_COLUMN and tickable:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    done = task["status"] == "done"
                    item.setCheckState(Qt.CheckState.Checked if done else Qt.CheckState.Unchecked)
                    item.setToolTip("Tick when done")
                if column == DUE_COLUMN and state is not None:
                    item.setText(f"{text} · {marks[state]}")
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    if state == "overdue":
                        item.setForeground(red)
                    item.setToolTip(f"{marks[state]}: {text}")
                self.tasks_table.setItem(row, column, item)
        self._show_task_count(len(tasks))

    def _show_task_count(self, shown: int) -> None:
        """Say how many tasks are listed, when a search or filter hides some."""
        total = len(self.viewmodel.tasks)
        if shown == total:
            text = f"{total} task" + ("" if total == 1 else "s")
        elif shown == 0:
            text = f"No tasks match (of {total})"
        else:
            text = f"Showing {shown} of {total} tasks"
        self.task_count_label.setText(text if total else "")

    def _fill_editor(self) -> None:
        """Load the open task into the editor -- unless the user is editing that same task."""
        vm = self.viewmodel
        target: int | str | None = vm.task_id if vm.task is not None else NEW_TASK
        same = target == self._form_task
        if not (same and self._form_dirty):
            self._load_form(vm.task)
            self._form_task = target
            self._form_dirty = False
        self._fill_assignees(keep_choice=same and self._form_dirty)
        self._fill_dependencies()
        self._fill_subtasks()

    def _load_form(self, task: dict | None) -> None:
        """Put ``task`` (or a blank new task) into the editor fields."""
        self.editor_box.setTitle(f"Task: {task['title']}" if task else "New task")
        self.save_task_button.setText("Save changes" if task else "Create task")
        self.title_input.setText(task["title"] if task else "")
        self.description_input.setPlainText((task or {}).get("description") or "")
        self.start_input.set_value(parse_day(task["start_date"]) if task else None)
        self._show_deadline(self.due_input, task)
        status = task["status"] if task else "todo"
        self.status_combo.setCurrentIndex(max(0, self.status_combo.findData(status)))
        self.progress_spin.setValue(task_percent(task) if task else 0)
        self._pending_assignee = task["assignee"]["id"] if task and task["assignee"] else None

    @staticmethod
    def _show_deadline(field: OptionalDateEdit, item: dict | None) -> None:
        """Put a task's or subtask's deadline in a due-date field: its exact time in
        this computer's zone, or (from an older server) just its date."""
        moment = due_moment(item) if item else None
        if moment is not None:
            field.set_moment(moment)
        else:
            field.set_value(parse_day(item["due_date"]) if item else None)

    def _fill_assignees(self, keep_choice: bool) -> None:
        """The assignee picker: "Unassigned" and the team's members."""
        current = self.assignee_combo.currentData() if keep_choice else self._pending_assignee
        self.assignee_combo.clear()
        self.assignee_combo.addItem("Unassigned", None)
        team = self.viewmodel.team
        for member in team["members"] if team else []:
            self.assignee_combo.addItem(member["name"], member["id"])
        self.assignee_combo.setCurrentIndex(max(0, self.assignee_combo.findData(current)))
        self._show_assign_me(self.assign_me_button, self.assignee_combo)

    def _show_assign_me(self, button: QPushButton, combo: QComboBox) -> None:
        """Show an "Assign to me" button only if you are on the team."""
        my_id = self.viewmodel.me.get("id")
        button.setVisible(my_id is not None and combo.findData(my_id) >= 0)

    def _fill_dependencies(self) -> None:
        """What the open task waits on, and the other tasks it could wait on."""
        vm = self.viewmodel
        titles = {t["id"]: t["title"] for t in vm.tasks}
        waits_on = vm.task["depends_on"] if vm.task else []
        self.dependencies_list.clear()
        for other in waits_on:
            item = QListWidgetItem(titles.get(other, f"Task {other}"))
            item.setData(ID_ROLE, other)
            self.dependencies_list.addItem(item)
        self.dependency_combo.clear()
        for task in vm.tasks:
            if vm.task and task["id"] != vm.task["id"] and task["id"] not in waits_on:
                self.dependency_combo.addItem(task["title"], task["id"])

    def _fill_subtasks(self) -> None:
        """The open task's subtasks as tick boxes, keeping the selected one selected."""
        selected = self._selected_subtask_id()
        self.subtasks_list.clear()
        for subtask in (self.viewmodel.task or {}).get("subtasks", []):
            item = QListWidgetItem(subtask_label(subtask))
            item.setData(ID_ROLE, subtask["id"])
            item.setData(TITLE_ROLE, subtask["title"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            done = subtask["status"] == "done"
            item.setCheckState(Qt.CheckState.Checked if done else Qt.CheckState.Unchecked)
            self.subtasks_list.addItem(item)
            if subtask["id"] == selected:
                self.subtasks_list.setCurrentItem(item)
        self._fill_subtask_editor()

    def _selected_subtask(self) -> dict | None:
        """The subtask selected in the list, as the server last sent it."""
        chosen = self._selected_subtask_id()
        subtasks = (self.viewmodel.task or {}).get("subtasks", [])
        return next((s for s in subtasks if s["id"] == chosen), None)

    def _selected_subtask_id(self) -> int | None:
        """The id of the subtask selected in the list, or None."""
        item = self.subtasks_list.currentItem()
        return item.data(ID_ROLE) if item else None

    def _fill_subtask_editor(self) -> None:
        """Show the selected subtask's title, status, assignee and dates, unless the user is
        editing that same subtask (so an automatic refresh can't wipe it)."""
        subtask = self._selected_subtask()
        self.subtask_editor.setVisible(subtask is not None)
        if subtask is None:
            self._subtask_form_id = None
            self._subtask_dirty = False
            return
        if subtask["id"] == self._subtask_form_id and self._subtask_dirty:
            return
        was_filling, self._filling = self._filling, True
        try:
            self.subtask_editor.setTitle(f"Subtask: {subtask['title']}")
            self.subtask_title_input.setText(subtask["title"])
            status_index = self.subtask_status_combo.findData(subtask["status"])
            self.subtask_status_combo.setCurrentIndex(max(0, status_index))
            self.subtask_assignee_combo.clear()
            self.subtask_assignee_combo.addItem("Unassigned", None)
            team = self.viewmodel.team
            for member in team["members"] if team else []:
                self.subtask_assignee_combo.addItem(member["name"], member["id"])
            current = subtask["assignee"]["id"] if subtask["assignee"] else None
            index = self.subtask_assignee_combo.findData(current)
            self.subtask_assignee_combo.setCurrentIndex(max(0, index))
            self._show_assign_me(self.subtask_assign_me_button, self.subtask_assignee_combo)
            self.subtask_start_input.set_value(parse_day(subtask["start_date"]))
            self._show_deadline(self.subtask_due_input, subtask)
        finally:
            self._filling = was_filling
        self._subtask_form_id = subtask["id"]
        self._subtask_dirty = False

    def _fill_unscheduled(self) -> None:
        """Name the tasks the chart can't draw because they have no dates."""
        rows = (self.viewmodel.gantt or {}).get("unscheduled", [])
        titles = [row["title"] for row in rows if row["kind"] == "task"]
        self.unscheduled_label.setText(
            "Not on the chart (no dates yet): " + ", ".join(titles) if titles else ""
        )
        self.unscheduled_label.setVisible(bool(titles))

    def _apply_permissions(self) -> None:
        """Show only the actions your role allows."""
        self._apply_read_only()
        vm = self.viewmodel
        team = vm.team
        manages = team is not None and permissions.can_manage_projects(vm.me, team)
        leads = team is not None and permissions.can_lead_project(vm.me, team, vm.project)
        has_project = vm.project is not None
        self.project_manage_panel.setVisible(manages or (leads and has_project))
        for widget in (self.new_project_input, self.create_project_button):
            widget.setVisible(manages)
        for widget in (
            self.rename_project_input,
            self.rename_project_button,
            self.complete_project_button,
        ):
            widget.setVisible(leads and has_project)
        for widget in (
            self.project_lead_label,
            self.project_lead_combo,
            self.delete_project_button,
        ):
            widget.setVisible(manages and has_project)
        can_delete = team is not None and permissions.can_delete_tasks(vm.me, team, vm.project)
        self.delete_task_button.setVisible(can_delete and vm.task is not None)
        self.delete_subtask_button.setVisible(can_delete)
        self.saved_task_panel.setVisible(vm.task is not None)
        self.open_task_folder_button.setVisible(vm.task is not None)

    def _set_busy(self, busy: bool) -> None:
        """Disable the controls while a request is in flight."""
        for widget in [*self._buttons, self.team_combo, self.projects_list, self.tasks_table]:
            widget.setEnabled(not busy)
        self._apply_read_only()

    @property
    def read_only(self) -> bool:
        """True when the chosen project is completed, so its work can't be changed."""
        project = self.viewmodel.project
        return project is not None and project["status"] == "completed"

    def _apply_read_only(self) -> None:
        """Grey out every way of changing a completed project's work (the server
        refuses those changes anyway), and say why. Tasks stay viewable."""
        read_only = self.read_only
        self.files_panel.set_read_only(read_only)
        self.editor_box.setEnabled(not read_only)
        self.new_task_button.setEnabled(not read_only and not self.viewmodel.busy)
        self.quick_add_input.setEnabled(not read_only and not self.viewmodel.busy)
        vm = self.viewmodel
        manages = vm.team is not None and permissions.can_lead_project(vm.me, vm.team, vm.project)
        self.read_only_label.setText(
            "This project is completed, so its tasks can't be changed. "
            + (
                "Reopen it on the left to make changes."
                if manages
                else "Ask the team lead to reopen it."
            )
            if read_only
            else ""
        )
        self.read_only_label.setVisible(read_only)
        # Choosing who leads it is still allowed: it changes the project, not its work.
        self.project_lead_combo.setEnabled(not self.viewmodel.busy)

    def _keep_unsaved_edits(self, _message: str) -> None:
        """A save was refused because someone else saved first: keep what the
        user typed in the editors (the reload that follows would otherwise
        replace it with the other person's version)."""
        if self._form_task is not None:
            self._form_dirty = True
        if self._subtask_form_id is not None:
            self._subtask_dirty = True

    def _mark_subtask_dirty(self, *_args) -> None:
        """The user changed the subtask editor (ignored while the screen refills it)."""
        if not self._filling:
            self._subtask_dirty = True

    def _on_progress_moved(self, percent: int) -> None:
        """The slider moved: show the status it means (0 to do, 100 done, else in progress)."""
        if self._filling:
            return
        status = status_for_percent(percent)
        index = self.status_combo.findData(str(status))
        if index >= 0 and index != self.status_combo.currentIndex():
            self.status_combo.setCurrentIndex(index)

    def _on_status_chosen(self, index: int) -> None:
        """The status was picked: move the slider to match (to do 0, done 100;
        in progress keeps a part-done value, else starts half way)."""
        if self._filling or index < 0:
            return
        status = TaskStatus(self.status_combo.itemData(index))
        percent = percent_for_status(status, self.progress_spin.value())
        if percent != self.progress_spin.value():
            self.progress_spin.setValue(percent)

    def _mark_dirty(self, *_args) -> None:
        """The user changed an editor field (ignored while the screen refills it)."""
        if not self._filling:
            self._form_dirty = True

    # ------------------------------------------------------------ actions

    def _on_team_chosen(self, index: int) -> None:
        """The user picked another team."""
        if not self._filling and index >= 0:
            self.viewmodel.select_team(self.team_combo.itemData(index))

    def _on_project_clicked(self, current: QListWidgetItem | None, _previous) -> None:
        """The user picked a project in the list."""
        if not self._filling and current is not None:
            self.viewmodel.select_project(current.data(ID_ROLE))

    def _create_project(self) -> None:
        """Create a project from the name box; clear the box once accepted."""
        self.viewmodel.create_project(self.new_project_input.text())
        if self.viewmodel.busy:
            self.new_project_input.clear()

    def _rename_project(self) -> None:
        """Rename the chosen project to what is in the rename box."""
        self.viewmodel.rename_project(self.rename_project_input.text())
        self.rename_project_input.setModified(False)

    def _toggle_project_completed(self) -> None:
        """Complete the chosen project, or reopen it."""
        project = self.viewmodel.project
        if project is not None:
            self.viewmodel.set_project_completed(project["status"] != "completed")

    def _on_project_lead_chosen(self, index: int) -> None:
        """The team's lead or an admin picked someone to lead the project."""
        project = self.viewmodel.project
        if self._filling or project is None or index < 0:
            return
        chosen = self.project_lead_combo.itemData(index)
        current = project["lead"]["id"] if project.get("lead") else None
        if chosen != current:
            self.viewmodel.set_project_lead(chosen)

    def _delete_project(self) -> None:
        """After confirming, delete the chosen project and its tasks."""
        project = self.viewmodel.project
        if project and self.confirm(
            "Delete project",
            f"Delete {project['name']} and all of its tasks? This can't be undone.",
        ):
            self.viewmodel.delete_project()

    def _on_only_mine_toggled(self, *_args) -> None:
        """Re-show the task list after the search, filter or "Only my work" changed."""
        was_filling, self._filling = self._filling, True
        try:
            self._fill_tasks()
        finally:
            self._filling = was_filling

    def _on_sort_changed(self, column: int, order: Qt.SortOrder) -> None:
        """A column heading was clicked: sort the list by it."""
        self._sort_column = column if 0 <= column < len(TASK_COLUMNS) else None
        self._sort_descending = order == Qt.SortOrder.DescendingOrder
        self._on_only_mine_toggled()

    def _on_task_ticked(self, item: QTableWidgetItem) -> None:
        """A row's Done box was ticked or unticked: mark the task done, or back to do."""
        if self._filling or item.column() != TITLE_COLUMN:
            return
        if not item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return
        task_id = item.data(ID_ROLE)
        task = next((t for t in self.viewmodel.tasks if t["id"] == task_id), None)
        if task is None:
            return
        done = item.checkState() == Qt.CheckState.Checked
        if done != (task["status"] == "done"):
            self.viewmodel.set_task_status(task_id, "done" if done else "todo")

    def _quick_add_task(self) -> None:
        """Create a to-do task from the quick-add box; clear the box once accepted."""
        if self.read_only:
            return
        self.viewmodel.create_task(
            {
                "title": self.quick_add_input.text(),
                "description": "",
                "assignee_id": None,
                "start_date": None,
                "due_date": None,
                "due_at": None,
                "status": "todo",
            }
        )
        if self.viewmodel.busy:
            self.quick_add_input.clear()

    def _assign_to_me(self, combo: QComboBox) -> None:
        """Pick yourself in an assignee drop-down (saved with the editor's Save button)."""
        index = combo.findData(self.viewmodel.me.get("id"))
        if index >= 0:
            combo.setCurrentIndex(index)

    def _new_task_shortcut(self) -> None:
        """Ctrl+N: a new task, if this project can take one."""
        if self.viewmodel.project is not None and not self.read_only and not self.viewmodel.busy:
            self.tabs.setCurrentIndex(0)
            self._start_new_task()

    def _search_shortcut(self) -> None:
        """Ctrl+F: jump to the task search box."""
        if self.viewmodel.project is not None:
            self.tabs.setCurrentIndex(0)
            self.task_search_input.setFocus()
            self.task_search_input.selectAll()

    def _on_task_clicked(self) -> None:
        """The user picked a task in the table: open it in the editor."""
        if self._filling:
            return
        items = self.tasks_table.selectedItems()
        if items:
            self.viewmodel.select_task(items[0].data(ID_ROLE))

    def _on_tab_changed(self, _index: int) -> None:
        """Opening the Files tab looks again at the folder and the server."""
        if self.tabs.currentWidget() is self.files_panel and not self.files_viewmodel.busy:
            self.files_viewmodel.refresh()

    def _open_task_folder(self) -> None:
        """Open the open task's folder in the project's files on this computer."""
        task = self.viewmodel.task
        if task is None:
            return
        folder = self.files_viewmodel.task_folder(task["id"])
        if folder is not None:
            self.files_panel.open_path(folder)
        elif not self.files_viewmodel.has_local_copy:
            self.error_label.show_message(
                "This project's files aren't on this computer yet: get them on the Files tab."
            )
        else:
            self.error_label.show_message(
                "This task's folder isn't on this computer yet: pull on the Files tab."
            )

    def _open_task_from_chart(self, task_id: int) -> None:
        """A Gantt bar was clicked: open that task on the Tasks tab."""
        self.tabs.setCurrentIndex(0)
        self.viewmodel.select_task(task_id)

    def _start_new_task(self) -> None:
        """Clear the editor for a new task."""
        self._filling = True
        try:
            self.tasks_table.clearSelection()
            self._load_form(None)
            self._fill_assignees(keep_choice=False)
        finally:
            self._filling = False
        self._form_task = NEW_TASK
        self._form_dirty = False
        self.viewmodel.select_task(None)
        self.title_input.setFocus()

    def form_fields(self) -> dict:
        """The editor's values, as the view model takes them."""
        return {
            "title": self.title_input.text(),
            "description": self.description_input.toPlainText(),
            "assignee_id": self.assignee_combo.currentData(),
            "start_date": self.start_input.value(),
            "due_date": self.due_input.value(),
            "due_at": self.due_input.moment(),
            "status": self.status_combo.currentData(),
            "percent_complete": self.progress_spin.value(),
        }

    def _save_task(self) -> None:
        """Create the new task, or save changes to the open one."""
        fields = self.form_fields()
        if self.viewmodel.task is None:
            self.viewmodel.create_task(fields)
        else:
            self.viewmodel.save_task(fields)
        if self.viewmodel.busy:  # accepted: the reload may refill the editor
            self._form_dirty = False

    def _delete_task(self) -> None:
        """After confirming, delete the open task."""
        task = self.viewmodel.task
        if task and self.confirm("Delete task", f"Delete {task['title']} and its subtasks?"):
            self.viewmodel.delete_task()

    def _add_dependency(self) -> None:
        """Make the open task wait on the task chosen in the picker."""
        other = self.dependency_combo.currentData()
        if other is not None:
            self.viewmodel.add_dependency(other)

    def _remove_dependency(self) -> None:
        """Stop the open task waiting on the selected task."""
        item = self.dependencies_list.currentItem()
        if item is not None:
            self.viewmodel.remove_dependency(item.data(ID_ROLE))

    def _add_subtask(self) -> None:
        """Add a subtask from the box; clear the box once accepted."""
        self.viewmodel.add_subtask(self.subtask_input.text())
        if self.viewmodel.busy:
            self.subtask_input.clear()

    def _on_subtask_ticked(self, item: QListWidgetItem) -> None:
        """A subtask box was ticked or unticked."""
        if not self._filling:
            done = item.checkState() == Qt.CheckState.Checked
            self.viewmodel.set_subtask_done(item.data(ID_ROLE), done)

    def _on_subtask_selected(self, *_args) -> None:
        """A different subtask was picked: show it in the editor."""
        if not self._filling:
            self._subtask_dirty = False
            self._fill_subtask_editor()

    def _save_subtask(self) -> None:
        """Save the editor's title, status, assignee and dates to the selected subtask."""
        subtask_id = self._selected_subtask_id()
        if subtask_id is None:
            return
        self.viewmodel.save_subtask(
            subtask_id,
            title=self.subtask_title_input.text(),
            status=self.subtask_status_combo.currentData(),
            assignee_id=self.subtask_assignee_combo.currentData(),
            start_date=self.subtask_start_input.value(),
            due_date=self.subtask_due_input.value(),
            due_at=self.subtask_due_input.moment(),
        )
        if self.viewmodel.busy:  # accepted: let the reload refill the editor
            self._subtask_dirty = False

    def _delete_subtask(self) -> None:
        """After confirming, delete the selected subtask."""
        item = self.subtasks_list.currentItem()
        if item and self.confirm("Delete subtask", f"Delete {item.data(TITLE_ROLE)}?"):
            self.viewmodel.delete_subtask(item.data(ID_ROLE))

    #: Set by the home screen when its offline banner already reports
    #: "can't reach the server", so this screen doesn't say it a second time.
    connection_errors_shown_elsewhere = False

    def _show_error(self, message: str) -> None:
        """Show an error, unless it is a connection error the offline banner already shows."""
        if self.connection_errors_shown_elsewhere and is_connection_error(message):
            message = ""
        self.error_label.show_message(message)
