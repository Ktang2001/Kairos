"""The Dashboard's Team Workload panel: who has how much open work.

Built from the ``workload`` part of GET /dashboard
(server/services/dashboard_service.py ``_workload``): every member of the
teams you can see, busiest first, with their open tasks, how many of those
are overdue, and their open subtasks. People with nothing assigned are listed
too, because on a workload view the person with no work matters as much as
the busiest.

One bar per person, all on one scale (the busiest person's open tasks fill the
width), in the same single series blue as Team Progress, so no legend. Bars
have no track: the bar is a count, not part of a whole. Each figure is also
printed in words beside the bar, so nothing depends on colour.
"""

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPaintEvent
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from client.views.progress_panel import series_blue
from client.views.widgets import ElidedLabel


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def workload_details(person: dict) -> str:
    """ "2 overdue · 3 open subtasks", or "Nothing assigned" for someone with no work."""
    bits = []
    if person["overdue"]:
        bits.append(f"{person['overdue']} overdue")
    if person.get("open_subtasks"):
        bits.append(_plural(person["open_subtasks"], "open subtask"))
    if bits:
        return " · ".join(bits)
    return "Nothing overdue" if person["open"] else "Nothing assigned"


def _bar_path(rect: QRectF, corner: float) -> QPainterPath:
    """A bar's outline as one shape: square where it starts (the baseline, on
    the left), rounded at its data end (the right)."""
    radius = min(corner, rect.width(), rect.height() / 2)
    path = QPainterPath()
    path.moveTo(rect.left(), rect.top())
    path.lineTo(rect.right() - radius, rect.top())
    path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + radius)
    path.lineTo(rect.right(), rect.bottom() - radius)
    path.quadTo(rect.right(), rect.bottom(), rect.right() - radius, rect.bottom())
    path.lineTo(rect.left(), rect.bottom())
    path.closeSubpath()
    return path


class WorkloadBar(QWidget):
    """One person's open tasks as a thin horizontal bar, against the busiest person."""

    HEIGHT = 10
    CORNER = 4

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fraction = 0.0
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def fraction(self) -> float:
        """The bar's length as a share of the full width, 0.0-1.0."""
        return self._fraction

    def set_value(self, value: int, largest: int) -> None:
        """Show ``value`` on a scale where ``largest`` fills the width."""
        self._fraction = max(0.0, min(1.0, value / largest)) if largest > 0 else 0.0
        self.update()

    def bar_rect(self) -> QRectF:
        """Where the bar is drawn (empty for zero)."""
        rect = QRectF(self.rect())
        rect.setWidth(rect.width() * self._fraction)
        return rect

    def sizeHint(self) -> QSize:
        return QSize(120, self.HEIGHT)

    def paintEvent(self, event: QPaintEvent) -> None:
        rect = self.bar_rect()
        if rect.width() <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(_bar_path(rect, self.CORNER), series_blue(self))
        painter.end()


class WorkloadRow(QWidget):
    """One person: name, bar and open-task figure, details beneath."""

    def __init__(
        self, person: dict, largest: int, is_me: bool, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        name = person["user"]["name"] + (" (you)" if is_me else "")
        self.name_label = ElidedLabel(name)
        self.bar = WorkloadBar()
        self.bar.set_value(person["open"], largest)
        self.figure_label = QLabel(_plural(person["open"], "task"))
        self.figure_label.setMinimumWidth(56)
        self.figure_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.detail_label = ElidedLabel(workload_details(person))
        self.detail_label.setProperty("muted", True)
        self.setToolTip(
            f"{name}: {_plural(person['open'], 'open task')}, {person['overdue']} overdue, "
            f"{_plural(person.get('open_subtasks', 0), 'open subtask')}"
        )

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.name_label, stretch=2)
        top.addWidget(self.bar, stretch=3)
        top.addWidget(self.figure_label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 4)
        layout.setSpacing(2)
        layout.addLayout(top)
        layout.addWidget(self.detail_label)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)


class WorkloadPanel(QGroupBox):
    """Team Workload: open work per person across the teams you can see."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Team Workload", parent)
        self.caption = QLabel("Open tasks per person, busiest first")
        self.caption.setProperty("muted", True)
        self.empty_label = QLabel("No teammates yet. Join or create a team to see its workload.")
        self.empty_label.setProperty("muted", True)
        self.empty_label.setWordWrap(True)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)

        self._rows_widget = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_widget)
        self._rows_layout.setContentsMargins(0, 0, 4, 0)
        self._rows_layout.addStretch()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self._rows_widget)
        # Room for about three people before the list scrolls.
        self.scroll.setMinimumHeight(150)
        #: The person rows currently shown, in the server's order (busiest first).
        self.rows: list[WorkloadRow] = []

        layout = QVBoxLayout(self)
        layout.addWidget(self.caption)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.scroll, stretch=1)
        self.show_data({}, None)

    def show_data(self, data: dict, my_id: int | None) -> None:
        """Fill the panel from a /dashboard response (``workload`` may be missing)."""
        people = data.get("workload") or []
        self.empty_label.setVisible(not people)
        for widget in (self.caption, self.summary_label, self.scroll):
            widget.setVisible(bool(people))

        idle = sum(1 for person in people if not person["open"])
        behind = sum(1 for person in people if person["overdue"])
        bits = [f"{len(people)} " + ("person" if len(people) == 1 else "people")]
        if behind:
            bits.append(f"{behind} with overdue work")
        if idle:
            bits.append(f"{idle} with nothing assigned")
        self.summary_label.setText(" · ".join(bits))

        for row in self.rows:
            self._rows_layout.removeWidget(row)
            row.deleteLater()
        largest = max((person["open"] for person in people), default=0)
        self.rows = [
            WorkloadRow(person, largest, person["user"]["id"] == my_id) for person in people
        ]
        for index, row in enumerate(self.rows):
            # Styled before it is measured (see ProgressPanel.show_data).
            row.ensurePolished()
            for child in row.findChildren(QWidget):
                child.ensurePolished()
            self._rows_layout.insertWidget(index, row)
