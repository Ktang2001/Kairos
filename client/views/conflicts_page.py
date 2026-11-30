"""The Conflicts page (left menu) (2026-11-28). Display only; ConflictsViewModel
does the work.

Left: pushes waiting for you to choose (you lead the team or the project, or
you're an admin), and your own pushes waiting for someone else. Right, for the
chosen one: its files, and for the chosen file both versions compared --

* **Side by side**: the two versions as the documents look (headings, bold,
  tables, a spreadsheet's grid, each slide's text), with added words green,
  removed words red and struck through, and formatting changes yellow with a
  note saying what changed. Spreadsheets are compared cell by cell, pictures
  shown next to each other.
* **Page pictures**: every page of both versions as it prints, side by side,
  with the areas that differ outlined (needs LibreOffice on the hosting
  computer).

Then, per file: keep the current version, keep theirs, or keep both (theirs is
saved next to it as "<name> (<who>'s version)"). "Open" opens either version in
Word, Excel, LibreOffice... "Apply decisions" puts the result on the server.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from client.viewmodels.conflicts_viewmodel import (
    KEEP_BOTH,
    KEEP_CURRENT,
    KEEP_INCOMING,
    ConflictsViewModel,
)
from client.views.document_render import page_html, rows_html, slides_html, summary_text
from client.views.page_compare import PageCompareView
from client.views.teams_view import ask_yes_no
from client.views.widgets import ErrorLabel

ID_ROLE = Qt.ItemDataRole.UserRole

#: The side-by-side view's pages.
MESSAGE, DOCUMENT, SPREADSHEET, IMAGES = range(4)
#: Which kinds of file the server compares (the rest: page pictures only).
COMPARED = frozenset({"document", "spreadsheet", "presentation"})

#: A changed cell's colour, by how it changed.
CELL_MARKS = {
    "added": "#c6efce",
    "removed": "#ffc7ce",
    "value": "#ffeb9c",
    "formula": "#ffeb9c",
    "format": "#cfe2ff",
}


def column_letter(number: int) -> str:
    """1 -> "A", 27 -> "AA": a spreadsheet's column name."""
    letters = ""
    while number > 0:
        number, rest = divmod(number - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _when(value: str | None) -> str:
    """A server time (naive UTC) for display, in this computer's time zone."""
    if not value:
        return ""
    moment = datetime.fromisoformat(value).replace(tzinfo=UTC).astimezone()
    return moment.strftime("%b %d, %Y %H:%M")


def conflict_label(conflict: dict) -> str:
    """A waiting push's line in the list."""
    files = len(conflict["file_paths"])
    return (
        f"{conflict['project_name']} ({conflict['team_name']})\n"
        f"{conflict['submitted_by']['name']} - {files} file{'' if files == 1 else 's'} - "
        f"{_when(conflict['created_at'])}"
    )


def kind_words(file: dict, who: str) -> str:
    """How a file came to be in conflict, in words."""
    return {
        "both_changed": f"changed on the server and by {who}",
        "both_added": f"added on the server and by {who}",
        "deleted_current": f"deleted on the server, changed by {who}",
        "deleted_incoming": f"changed on the server, deleted by {who}",
    }.get(file["kind"], "changed by both")


def choice_words(keep: str | None, who: str) -> str:
    return {
        KEEP_CURRENT: "keep the current version",
        KEEP_INCOMING: f"keep {who}'s version",
        KEEP_BOTH: "keep both",
    }.get(keep or "", "choose what to keep")


class ConflictsPage(QWidget):
    """The Conflicts page."""

    def __init__(self, viewmodel: ConflictsViewModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewmodel = viewmodel
        #: Replaced in tests.
        self.confirm: Callable[[str, str], bool] = lambda title, question: ask_yes_no(
            self, title, question
        )
        self.open_path: Callable[[Path], None] = lambda path: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(path))
        )
        self._filling = False
        self._shown_file: str | None = None
        self._pages_for: str | None = None
        self._syncing = False

        # ------------------------------------------------------ left: lists
        self.refresh_button = QPushButton("Refresh")
        self.waiting_list = QListWidget()
        self.mine_list = QListWidget()
        self.mine_list.setMaximumHeight(160)
        left_panel = QWidget()
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(0, 0, 0, 0)
        heading = QHBoxLayout()
        title = QLabel("Conflicts")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        heading.addWidget(title)
        heading.addStretch()
        heading.addWidget(self.refresh_button)
        left.addLayout(heading)
        left.addWidget(QLabel("Waiting for you to choose"))
        left.addWidget(self.waiting_list, stretch=1)
        left.addWidget(QLabel("Your changes waiting for a lead"))
        left.addWidget(self.mine_list)

        # ----------------------------------------------- right: the conflict
        self.empty_label = QLabel()
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.heading_label = QLabel()
        self.heading_label.setWordWrap(True)
        self.heading_label.setStyleSheet("font-weight: 600;")
        self.files_list = QListWidget()
        self.files_list.setMaximumHeight(120)
        self.file_label = QLabel()
        self.file_label.setWordWrap(True)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)

        # Side by side.
        self.side_message = QLabel()
        self.side_message.setWordWrap(True)
        self.side_message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.current_header = QLabel()
        self.incoming_header = QLabel()
        for header in (self.current_header, self.incoming_header):
            header.setWordWrap(True)
            header.setStyleSheet("font-weight: 600;")
        self.current_text = QTextBrowser()
        self.incoming_text = QTextBrowser()
        self.current_table = QTableWidget()
        self.incoming_table = QTableWidget()
        for table in (self.current_table, self.incoming_table):
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.sheet_combo = QComboBox()
        self.cell_changes_list = QListWidget()
        self.cell_changes_list.setMaximumHeight(110)
        self.image_compare = PageCompareView()

        documents = QSplitter()
        documents.addWidget(self._column(self.current_header, self.current_text))
        documents.addWidget(self._column(self.incoming_header, self.incoming_text))
        self.sheet_current_header = QLabel()
        self.sheet_incoming_header = QLabel()
        sheets = QWidget()
        sheet_layout = QVBoxLayout(sheets)
        sheet_layout.setContentsMargins(0, 0, 0, 0)
        sheet_row = QHBoxLayout()
        sheet_row.addWidget(QLabel("Sheet:"))
        sheet_row.addWidget(self.sheet_combo, stretch=1)
        sheet_layout.addLayout(sheet_row)
        grids = QSplitter()
        grids.addWidget(self._column(self.sheet_current_header, self.current_table))
        grids.addWidget(self._column(self.sheet_incoming_header, self.incoming_table))
        sheet_layout.addWidget(grids, stretch=1)
        sheet_layout.addWidget(QLabel("Changed cells (click one to find it)"))
        sheet_layout.addWidget(self.cell_changes_list)

        self.side_stack = QStackedWidget()
        self.side_stack.addWidget(self.side_message)  # MESSAGE
        self.side_stack.addWidget(documents)  # DOCUMENT
        self.side_stack.addWidget(sheets)  # SPREADSHEET
        self.side_stack.addWidget(self.image_compare)  # IMAGES

        # Page pictures.
        self.page_compare = PageCompareView()
        self.views = QTabWidget()
        self.views.addTab(self.side_stack, "Side by side")
        self.views.addTab(self.page_compare, "Page pictures")

        # Deciding.
        self.keep_current_button = QPushButton("Keep current version")
        self.keep_incoming_button = QPushButton("Keep their version")
        self.keep_both_button = QPushButton("Keep both")
        self.keep_both_button.setToolTip(
            "Keep the current version, and save theirs next to it with their name added"
        )
        self.open_current_button = QPushButton("Open current")
        self.open_incoming_button = QPushButton("Open theirs")
        choice_row = QHBoxLayout()
        choice_row.addWidget(self.keep_current_button)
        choice_row.addWidget(self.keep_incoming_button)
        choice_row.addWidget(self.keep_both_button)
        choice_row.addStretch()
        choice_row.addWidget(self.open_current_button)
        choice_row.addWidget(self.open_incoming_button)
        self.choice_panel = QWidget()
        choice_panel_layout = QVBoxLayout(self.choice_panel)
        choice_panel_layout.setContentsMargins(0, 0, 0, 0)
        choice_panel_layout.addLayout(choice_row)
        self.apply_button = QPushButton("Apply decisions")
        self.apply_button.setStyleSheet("font-weight: 600;")
        apply_row = QHBoxLayout()
        self.decided_label = QLabel()
        apply_row.addWidget(self.decided_label, stretch=1)
        apply_row.addWidget(self.apply_button)
        choice_panel_layout.addLayout(apply_row)
        self.waiting_note = QLabel()
        self.waiting_note.setWordWrap(True)

        self.detail_panel = QWidget()
        detail = QVBoxLayout(self.detail_panel)
        detail.setContentsMargins(0, 0, 0, 0)
        detail.addWidget(self.heading_label)
        detail.addWidget(self.files_list)
        detail.addWidget(self.file_label)
        detail.addWidget(self.summary_label)
        detail.addWidget(self.views, stretch=1)
        detail.addWidget(self.choice_panel)
        detail.addWidget(self.waiting_note)

        right_panel = QWidget()
        right = QVBoxLayout(right_panel)
        right.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.empty_label)
        right.addWidget(self.detail_panel, stretch=1)

        splitter = QSplitter()
        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([260, 1000])

        self.notice_label = QLabel()
        self.notice_label.setWordWrap(True)
        self.notice_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label = ErrorLabel()
        layout = QVBoxLayout(self)
        layout.addWidget(splitter, stretch=1)
        layout.addWidget(self.notice_label)
        layout.addWidget(self.error_label)

        # ----------------------------------------------------------- wiring
        self.refresh_button.clicked.connect(viewmodel.refresh)
        self.waiting_list.currentItemChanged.connect(
            lambda item, _old: self._on_conflict_clicked(item, self.mine_list)
        )
        self.mine_list.currentItemChanged.connect(
            lambda item, _old: self._on_conflict_clicked(item, self.waiting_list)
        )
        self.files_list.currentItemChanged.connect(lambda *_: self._show_file())
        self.views.currentChanged.connect(lambda _index: self._load_pages_if_showing())
        self.sheet_combo.currentIndexChanged.connect(lambda _index: self._fill_sheet())
        self.cell_changes_list.currentItemChanged.connect(lambda item, _old: self._find_cell(item))
        self.keep_current_button.clicked.connect(lambda: self._choose(KEEP_CURRENT))
        self.keep_incoming_button.clicked.connect(lambda: self._choose(KEEP_INCOMING))
        self.keep_both_button.clicked.connect(lambda: self._choose(KEEP_BOTH))
        self.open_current_button.clicked.connect(lambda: self._open(KEEP_CURRENT))
        self.open_incoming_button.clicked.connect(lambda: self._open(KEEP_INCOMING))
        self.apply_button.clicked.connect(self._apply)
        self._sync_scrolling(self.current_text, self.incoming_text)
        self._sync_scrolling(self.current_table, self.incoming_table)

        viewmodel.changed.connect(self._render)
        viewmodel.busy_changed.connect(lambda _busy: self._apply_buttons())
        viewmodel.error_changed.connect(self.error_label.show_message)
        viewmodel.notice_changed.connect(self.notice_label.setText)
        viewmodel.comparison_ready.connect(self._on_comparison_ready)
        viewmodel.pages_ready.connect(self._on_pages_ready)
        viewmodel.images_ready.connect(self._on_images_ready)
        viewmodel.file_ready.connect(lambda path: self.open_path(Path(path)))
        self._render()

    @staticmethod
    def _column(header: QLabel, body: QWidget) -> QWidget:
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(header)
        layout.addWidget(body, stretch=1)
        return column

    def _sync_scrolling(self, first, second) -> None:
        """Scroll the two versions together."""
        for one, other in ((first, second), (second, first)):
            for bar, other_bar in (
                (one.verticalScrollBar(), other.verticalScrollBar()),
                (one.horizontalScrollBar(), other.horizontalScrollBar()),
            ):
                bar.valueChanged.connect(
                    lambda value, bar=bar, other_bar=other_bar: self._follow(bar, other_bar, value)
                )

    def _follow(self, bar, other_bar, value: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            span = bar.maximum() or 1
            other_bar.setValue(round(value / span * other_bar.maximum()))
        finally:
            self._syncing = False

    # ------------------------------------------------------------- render

    @property
    def who(self) -> str:
        """The first name of whoever pushed the chosen conflict."""
        return self.viewmodel.submitter_name

    def _render(self) -> None:
        vm = self.viewmodel
        self._filling = True
        try:
            self._fill_list(self.waiting_list, vm.waiting_for_me)
            self._fill_list(self.mine_list, vm.my_waiting)
            self._fill_detail()
        finally:
            self._filling = False
        self._show_file()

    def _fill_list(self, widget: QListWidget, conflicts: list[dict]) -> None:
        widget.clear()
        for conflict in conflicts:
            item = QListWidgetItem(conflict_label(conflict))
            item.setData(ID_ROLE, conflict["id"])
            widget.addItem(item)
            if conflict["id"] == self.viewmodel.selected_id:
                widget.setCurrentItem(item)

    def _fill_detail(self) -> None:
        vm = self.viewmodel
        detail = vm.detail
        self.detail_panel.setVisible(detail is not None)
        self.empty_label.setVisible(detail is None)
        if detail is None:
            if not vm.loaded:
                self.empty_label.setText("Looking for conflicts...")
            elif vm.selected_id is not None:
                self.empty_label.setText("Opening...")
            elif not vm.conflicts:
                self.empty_label.setText(
                    "No conflicts. When two people change the same file, the push waits "
                    "here for the team's lead, the project's lead or an admin to choose "
                    "which version to keep."
                )
            else:
                self.empty_label.setText("Choose a conflict on the left.")
            self._shown_file = None
            return
        who = self.who
        count = len(detail["files"])
        self.heading_label.setText(
            f"{detail['submitted_by']['name']} pushed changes to {detail['project_name']} "
            f"({detail['team_name']}) on {_when(detail['created_at'])}. "
            f"{'This file was' if count == 1 else f'These {count} files were'} also changed "
            "by someone else. Everything else they pushed is kept either way."
        )
        selected = self._selected_path()
        self.files_list.clear()
        for file in detail["files"]:
            item = QListWidgetItem(
                f"{file['path']}  -  {kind_words(file, who)}  -  "
                f"{choice_words(vm.choices.get(file['path']), who)}"
            )
            item.setData(ID_ROLE, file["path"])
            self.files_list.addItem(item)
            if file["path"] == selected:
                self.files_list.setCurrentItem(item)
        if self.files_list.currentItem() is None and self.files_list.count():
            self.files_list.setCurrentRow(0)
        self.keep_incoming_button.setText(f"Keep {who}'s version")
        self.open_incoming_button.setText(f"Open {who}'s")
        self.choice_panel.setVisible(vm.can_resolve)
        self.waiting_note.setVisible(not vm.can_resolve)
        self.waiting_note.setText(
            "Waiting for the team's lead, the project's lead or an admin to choose. "
            "Your versions are safe on the server meanwhile."
        )
        decided = sum(1 for f in detail["files"] if f["path"] in vm.choices)
        self.decided_label.setText(f"Decided {decided} of {count}.")
        self._apply_buttons()

    def _selected_path(self) -> str | None:
        item = self.files_list.currentItem()
        return item.data(ID_ROLE) if item else None

    def _apply_buttons(self) -> None:
        vm = self.viewmodel
        file = vm.file(self._selected_path() or "")
        busy = vm.busy
        can = vm.can_resolve and file is not None and not busy
        self.keep_current_button.setEnabled(can)
        self.keep_incoming_button.setEnabled(can)
        both_sides = file is not None and file["current"] is not None and file["incoming"]
        self.keep_both_button.setEnabled(can and bool(both_sides))
        self.open_current_button.setEnabled(file is not None and file["current"] is not None)
        self.open_incoming_button.setEnabled(file is not None and file["incoming"] is not None)
        self.apply_button.setEnabled(vm.all_chosen and vm.can_resolve and not busy)
        self.refresh_button.setEnabled(not busy)

    # ------------------------------------------------------ one file shown

    def _side_titles(self, file: dict) -> tuple[str, str]:
        current, incoming = file["current"], file["incoming"]
        left = "Current version (on the server)"
        if current and current.get("changed_by"):
            left += f" - last changed by {current['changed_by']}, {_when(current['changed_at'])}"
        if current is None:
            left += " - deleted"
        right = f"{self.who}'s version (waiting)"
        if incoming is None:
            right += " - deleted"
        return left, right

    def _show_file(self) -> None:
        """Show the chosen file's comparison (fetching it if needed)."""
        if self._filling:
            return
        vm = self.viewmodel
        path = self._selected_path()
        file = vm.file(path or "")
        self._apply_buttons()
        if file is None:
            self._shown_file = None
            return
        if path == self._shown_file:
            return
        self._shown_file = path
        self._pages_for = None
        left, right = self._side_titles(file)
        for current, incoming in (
            (self.current_header, self.incoming_header),
            (self.sheet_current_header, self.sheet_incoming_header),
        ):
            current.setText(left)
            incoming.setText(right)
        self.page_compare.set_titles("Current version", f"{self.who}'s version")
        self.image_compare.set_titles("Current version", f"{self.who}'s version")
        self.page_compare.set_message("Open this tab to make the page pictures.")
        self.file_label.setText(f"{path}: {kind_words(file, self.who)}.")
        self.summary_label.setText("")
        kind = file["compare_kind"]
        if kind in COMPARED:
            if path in vm.comparisons:
                self._show_comparison(path)
            else:
                self._message("Comparing the two versions...")
                vm.compare(path)
        elif kind == "image":
            self.side_stack.setCurrentIndex(IMAGES)
            self.image_compare.set_message("Loading both pictures...")
            vm.load_images(path)
        else:
            self._message(
                "Kairos can't show this kind of file side by side. Use the page pictures, or "
                "open both versions in the program they belong to."
            )
        self._load_pages_if_showing()

    def _message(self, text: str) -> None:
        self.side_stack.setCurrentIndex(MESSAGE)
        self.side_message.setText(text)

    def _on_comparison_ready(self, path: str) -> None:
        if path == self._selected_path():
            self._show_comparison(path)

    def _show_comparison(self, path: str) -> None:
        result = self.viewmodel.comparisons[path]
        if result.get("problem"):
            self._message(result["problem"])
            return
        kind = result["kind"]
        self.summary_label.setText(summary_text(result))
        if kind == "spreadsheet":
            self.side_stack.setCurrentIndex(SPREADSHEET)
            self.sheet_combo.blockSignals(True)
            self.sheet_combo.clear()
            first_changed = 0
            for index, sheet in enumerate(result["sheets"]):
                self.sheet_combo.addItem(f"{sheet['name']} ({sheet['change']})")
                if sheet["change"] != "same" and not first_changed:
                    first_changed = index
            self.sheet_combo.setCurrentIndex(first_changed)
            self.sheet_combo.blockSignals(False)
            self._fill_sheet()
            return
        self.side_stack.setCurrentIndex(DOCUMENT)
        if kind == "presentation":
            current, incoming = slides_html(result["slides"], "a"), slides_html(
                result["slides"], "b"
            )
        else:
            current, incoming = rows_html(result["rows"], "a"), rows_html(result["rows"], "b")
        self.current_text.setHtml(page_html(current))
        self.incoming_text.setHtml(page_html(incoming))

    def _fill_sheet(self) -> None:
        path = self._selected_path()
        result = self.viewmodel.comparisons.get(path or "")
        index = self.sheet_combo.currentIndex()
        if result is None or not 0 <= index < len(result.get("sheets", [])):
            return
        sheet = result["sheets"][index]
        sides = (sheet["a"] or {}, sheet["b"] or {})
        rows = max(side.get("max_row", 0) for side in sides)
        columns = max(side.get("max_col", 0) for side in sides)
        letters = [column_letter(c) for c in range(1, columns + 1)]
        for table, side in zip((self.current_table, self.incoming_table), sides, strict=True):
            table.clear()
            table.setRowCount(rows)
            table.setColumnCount(columns)
            table.setHorizontalHeaderLabels(letters)
            for ref, cell in side.get("cells", {}).items():
                self._put_cell(table, ref, cell, sheet["changed"].get(ref))
            for ref, change in sheet["changed"].items():
                if ref not in side.get("cells", {}):
                    self._put_cell(table, ref, None, change)
        self.cell_changes_list.clear()
        for ref in sorted(sheet["changed"], key=_cell_position):
            item = QListWidgetItem(f"{ref}: {sheet['changed'][ref]['note']}")
            item.setData(ID_ROLE, ref)
            self.cell_changes_list.addItem(item)

    def _put_cell(self, table: QTableWidget, ref: str, cell: dict | None, change: dict | None):
        row, column = _cell_position(ref)
        if row >= table.rowCount() or column >= table.columnCount():
            return
        item = QTableWidgetItem(cell["v"] if cell else "")
        if cell:
            fmt = cell["fmt"]
            font = QFont()
            font.setBold(bool(fmt.get("b")))
            font.setItalic(bool(fmt.get("i")))
            font.setUnderline(bool(fmt.get("u")))
            font.setStrikeOut(bool(fmt.get("s")))
            item.setFont(font)
            if fmt.get("color"):
                item.setForeground(QBrush(QColor(fmt["color"])))
            if fmt.get("fill"):
                item.setBackground(QBrush(QColor(fmt["fill"])))
            if cell.get("f"):
                item.setToolTip(f"Formula: {cell['f']}")
        if change:
            item.setBackground(QBrush(QColor(CELL_MARKS.get(change["kind"], "#ffeb9c"))))
            item.setForeground(QBrush(QColor("#1f1f1f")))
            item.setToolTip(change["note"])
        table.setItem(row, column, item)

    def _find_cell(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        row, column = _cell_position(item.data(ID_ROLE))
        for table in (self.current_table, self.incoming_table):
            if row < table.rowCount() and column < table.columnCount():
                table.setCurrentCell(row, column)
                table.scrollToItem(table.item(row, column) or QTableWidgetItem())

    def _load_pages_if_showing(self) -> None:
        """Make the page pictures once their tab is opened (they take a moment)."""
        path = self._selected_path()
        if self.views.currentWidget() is not self.page_compare or path is None:
            return
        if self._pages_for == path:
            return
        self._pages_for = path
        file = self.viewmodel.file(path)
        if file is not None and file["compare_kind"] == "image":
            self.page_compare.set_message("Loading both pictures...")
            self.viewmodel.load_images(path)
        else:
            self.page_compare.set_message(
                "Making the page pictures (LibreOffice is turning both versions into pages)..."
            )
            self.viewmodel.load_pages(path)

    def _on_pages_ready(self, path: str, current: str, incoming: str) -> None:
        if path == self._selected_path():
            self.page_compare.show_pdfs(current, incoming)

    def _on_images_ready(self, path: str, current: str, incoming: str) -> None:
        if path == self._selected_path():
            self.image_compare.show_images(current, incoming)
            if self._pages_for == path:
                self.page_compare.show_images(current, incoming)

    # ------------------------------------------------------------ actions

    def _on_conflict_clicked(self, item: QListWidgetItem | None, other: QListWidget) -> None:
        if self._filling or item is None:
            return
        self._filling = True
        try:
            other.clearSelection()
            other.setCurrentItem(None)
        finally:
            self._filling = False
        self._shown_file = None
        self.viewmodel.select(item.data(ID_ROLE))

    def _choose(self, keep: str) -> None:
        path = self._selected_path()
        if path is None:
            return
        self.viewmodel.choose(path, keep)
        # Move on to the next file still to decide.
        for row in range(self.files_list.count()):
            candidate = self.files_list.item(row).data(ID_ROLE)
            if candidate not in self.viewmodel.choices:
                self.files_list.setCurrentRow(row)
                break

    def _open(self, side: str) -> None:
        path = self._selected_path()
        if path is not None:
            self.viewmodel.open_version(path, side)

    def _apply(self) -> None:
        vm = self.viewmodel
        if vm.detail is None:
            return
        lines = "\n".join(
            f"- {f['path']}: {choice_words(vm.choices.get(f['path']), self.who)}"
            for f in vm.detail["files"]
        )
        if self.confirm(
            "Apply decisions",
            f"Put this on the server for everyone?\n\n{lines}\n\nBoth versions stay in the "
            "project's history either way.",
        ):
            vm.apply()


def _cell_position(ref: str) -> tuple[int, int]:
    """ "B3" -> (row 2, column 1), counting from 0."""
    letters = "".join(ch for ch in ref if ch.isalpha())
    digits = "".join(ch for ch in ref if ch.isdigit())
    column = 0
    for ch in letters.upper():
        column = column * 26 + (ord(ch) - 64)
    return (int(digits) - 1 if digits else 0), max(column - 1, 0)
