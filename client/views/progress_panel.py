"""The Dashboard's Team Progress panel: task and project completion statistics.

Built from the ``overview`` and ``projects`` parts of GET /dashboard
(server/services/dashboard_service.py):

* the headline: how much of the team's work is done, as a percentage with a
  meter, then the status breakdown, subtasks, on-time rate and recent figures;
* tasks finished in each of the last six 7-day stretches, as a small column
  chart;
* one meter row per project, with its own details underneath.

Chart choices follow the data-viz guidance used for this project: one hue
(single series, so no legend), thin marks with rounded data ends anchored to
the baseline, a value printed on the latest column only, hover text on every
column, and the whole series readable as text (the chart's tooltip), so no
figure depends on colour. The blue is the reference palette's first slot,
stepped for each theme; both pass 3:1 contrast against the app's backgrounds
(#2a78d6 on #F5F6F8: 4.1:1, #3987e5 on #1E1F22: 4.5:1).

Fields are read with ``get``: a server from before these statistics existed
sends none, and the panel shows what it has.
"""

from datetime import date

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from client.views.widgets import ElidedLabel, is_dark

#: The series blue, per theme (reference palette slot 1).
BLUE_ON_LIGHT = QColor("#2a78d6")
BLUE_ON_DARK = QColor("#3987e5")
#: A meter's unfilled track: a lighter step of the same blue.
TRACK_ALPHA = 60


def series_blue(widget: QWidget) -> QColor:
    """The chart blue for the widget's current theme."""
    return QColor(BLUE_ON_DARK if is_dark(widget) else BLUE_ON_LIGHT)


def _short(day: str) -> str:
    """An API date as "Nov 14"."""
    return date.fromisoformat(day).strftime("%b %d")


def _percent(value: float) -> str:
    """A percentage without a pointless ".0": 58.3 -> "58.3%", 50.0 -> "50%"."""
    return f"{value:g}%"


class MeterBar(QWidget):
    """A thin meter: one ratio against its whole, rounded at both ends."""

    HEIGHT = 8

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fraction = 0.0
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def fraction(self) -> float:
        """How full the meter is, 0.0-1.0."""
        return self._fraction

    def set_percent(self, percent: float) -> None:
        """Fill to ``percent`` (0-100; values outside are clamped)."""
        self._fraction = max(0.0, min(1.0, percent / 100))
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        """The track, then the filled part on top."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        blue = series_blue(self)
        track = QColor(blue)
        track.setAlpha(TRACK_ALPHA)
        rect = QRectF(self.rect())
        radius = rect.height() / 2
        painter.setBrush(track)
        painter.drawRoundedRect(rect, radius, radius)
        if self._fraction > 0:
            filled = QRectF(rect)
            filled.setWidth(max(rect.height(), rect.width() * self._fraction))
            painter.setBrush(blue)
            painter.drawRoundedRect(filled, radius, radius)
        painter.end()


def _column_path(rect: QRectF, corner: float) -> QPainterPath:
    """A column's outline as one shape: rounded at the top (its data end),
    square where it stands on the baseline. One shape, so no seam shows
    between a rounded part and a square part."""
    radius = min(corner, rect.height(), rect.width() / 2)
    path = QPainterPath()
    path.moveTo(rect.left(), rect.bottom())
    path.lineTo(rect.left(), rect.top() + radius)
    path.quadTo(rect.left(), rect.top(), rect.left() + radius, rect.top())
    path.lineTo(rect.right() - radius, rect.top())
    path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + radius)
    path.lineTo(rect.right(), rect.bottom())
    path.closeSubpath()
    return path


class WeeklyChart(QWidget):
    """Tasks finished in each of the last few 7-day stretches, as columns.

    ``weeks`` is the server's ``completed_by_week``: ``[{"ends", "done"}, ...]``,
    oldest first.
    """

    #: Space below the baseline for the date labels, and above for the value.
    LABEL_HEIGHT = 18
    TOP_ROOM = 18
    MAX_BAR_WIDTH = 24
    CORNER = 4

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(110)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._weeks: list[dict] = []

    @property
    def weeks(self) -> list[dict]:
        """The weeks shown, oldest first."""
        return self._weeks

    def sizeHint(self) -> QSize:
        """A short strip; the width follows the panel."""
        return QSize(240, 110)

    def set_weeks(self, weeks: list[dict]) -> None:
        """Show these weeks; the tooltip lists every one as text."""
        self._weeks = list(weeks)
        lines = [f"{self.describe(i)}" for i in range(len(self._weeks))]
        self.setToolTip("Tasks finished per 7 days, oldest first:\n" + "\n".join(lines))
        self.update()

    def describe(self, index: int) -> str:
        """One column as text: "7 days to Nov 14: 3 tasks finished"."""
        week = self._weeks[index]
        noun = "task" if week["done"] == 1 else "tasks"
        return f"7 days to {_short(week['ends'])}: {week['done']} {noun} finished"

    def bar_rect(self, index: int) -> QRectF:
        """Column ``index``: its height in proportion to the busiest week."""
        slot = self.width() / max(1, len(self._weeks))
        bar_width = min(self.MAX_BAR_WIDTH, slot * 0.6)
        baseline = self.height() - self.LABEL_HEIGHT
        busiest = max((w["done"] for w in self._weeks), default=0)
        usable = baseline - self.TOP_ROOM
        height = usable * self._weeks[index]["done"] / busiest if busiest else 0
        left = slot * index + (slot - bar_width) / 2
        return QRectF(left, baseline - height, bar_width, height)

    def bar_at(self, point: QPointF) -> int | None:
        """The column whose slot is under ``point`` (the whole slot is the target)."""
        if not self._weeks or not 0 <= point.y() <= self.height():
            return None
        index = int(point.x() // (self.width() / len(self._weeks)))
        return index if 0 <= index < len(self._weeks) else None

    def paintEvent(self, event: QPaintEvent) -> None:
        """Columns on a recessive baseline, dates under them, the latest value on top."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        text = self.palette().text().color()
        muted = QColor(text)
        muted.setAlpha(150)
        baseline = self.height() - self.LABEL_HEIGHT
        grid = QColor(text)
        grid.setAlpha(50)
        painter.setPen(QPen(grid, 1))
        painter.drawLine(QPointF(0, baseline), QPointF(self.width(), baseline))
        if not self._weeks:
            painter.end()
            return
        blue = series_blue(self)
        slot = self.width() / len(self._weeks)
        for index, week in enumerate(self._weeks):
            rect = self.bar_rect(index)
            if rect.height() > 0:
                # Rounded at the data end only; square where it meets the baseline.
                painter.fillPath(_column_path(rect, self.CORNER), blue)
            painter.setPen(muted)
            painter.drawText(
                QRectF(slot * index, baseline + 2, slot, self.LABEL_HEIGHT - 2),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                _short(week["ends"]),
            )
        # A value on the latest column only; the rest are in the hover text.
        latest = len(self._weeks) - 1
        rect = self.bar_rect(latest)
        painter.setPen(text)
        bold = QFont(painter.font())
        bold.setBold(True)
        painter.setFont(bold)
        painter.drawText(
            QRectF(slot * latest, rect.top() - self.TOP_ROOM, slot, self.TOP_ROOM),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
            str(self._weeks[latest]["done"]),
        )
        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Hovering a column shows its week and count."""
        index = self.bar_at(event.position())
        if index is None:
            QToolTip.hideText()
        else:
            QToolTip.showText(event.globalPosition().toPoint(), self.describe(index), self)
        super().mouseMoveEvent(event)


class ProjectRow(QWidget):
    """One project in the meter list: name, meter and figure, details beneath."""

    def __init__(self, project: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name_label = ElidedLabel(f"{project['name']} ({project['team_name']})")
        self.meter = MeterBar()
        self.meter.set_percent(project["percent_complete"])
        self.figure_label = QLabel(_percent(project["percent_complete"]))
        self.figure_label.setMinimumWidth(44)
        self.figure_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.detail_label = ElidedLabel(project_details(project))
        self.detail_label.setProperty("muted", True)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.name_label, stretch=2)
        top.addWidget(self.meter, stretch=3)
        top.addWidget(self.figure_label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 4)
        layout.setSpacing(2)
        layout.addLayout(top)
        layout.addWidget(self.detail_label)
        # Never squashed below its natural height: the list scrolls instead.
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)


def project_details(project: dict) -> str:
    """A project's details line: counts that matter, zeros left out."""
    tasks = project["tasks"]
    parts = [
        f"{tasks['done']} of {tasks['total']} tasks done" if tasks["total"] else "No tasks yet"
    ]
    if tasks.get("in_progress"):
        parts.append(f"{tasks['in_progress']} in progress")
    if project.get("overdue"):
        parts.append(f"{project['overdue']} overdue")
    if project.get("due_soon"):
        parts.append(f"{project['due_soon']} due soon")
    if project.get("unassigned_open"):
        parts.append(f"{project['unassigned_open']} unassigned")
    subtasks = project.get("subtasks") or {}
    if subtasks.get("total"):
        parts.append(f"subtasks {subtasks['done']}/{subtasks['total']}")
    if project.get("completed_recently"):
        parts.append(f"{project['completed_recently']} finished this week")
    if project["status"] == "completed":
        parts.append("project completed")
    return " · ".join(parts)


class ProgressPanel(QGroupBox):
    """Team Progress: completion statistics across the teams you can see."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Team Progress", parent)
        self.empty_label = QLabel("No tasks or projects yet.")
        self.empty_label.setProperty("muted", True)

        self.hero_label = QLabel("—")
        self.hero_label.setObjectName("progressHero")
        # A stylesheet, not setFont: the theme's stylesheet sizes every label
        # and would win over a font set in code.
        self.hero_label.setStyleSheet("font-size: 28px; font-weight: 700;")
        self.hero_caption = QLabel()
        self.hero_caption.setProperty("muted", True)
        self.overall_meter = MeterBar()
        hero_row = QHBoxLayout()
        hero_row.addWidget(self.hero_label)
        hero_row.addWidget(self.hero_caption, stretch=1, alignment=Qt.AlignmentFlag.AlignBottom)

        self.breakdown_label = QLabel()
        self.on_time_label = QLabel()
        self.recent_label = QLabel()
        for label in (self.breakdown_label, self.on_time_label, self.recent_label):
            label.setWordWrap(True)

        self.chart_title = QLabel("Tasks finished per week")
        self.chart_title.setProperty("muted", True)
        self.chart = WeeklyChart()

        self.projects_title = QLabel("Projects")
        self.projects_title.setProperty("muted", True)
        self._rows_widget = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_widget)
        self._rows_layout.setContentsMargins(0, 0, 4, 0)
        self._rows_layout.addStretch()
        rows_scroll = QScrollArea()
        rows_scroll.setWidgetResizable(True)
        rows_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        rows_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rows_scroll.setWidget(self._rows_widget)
        #: The project rows currently shown, in the server's order.
        self.project_rows: list[ProjectRow] = []

        # The summary and the weekly chart side by side, so the project list
        # below keeps most of the panel's height.
        summary = QVBoxLayout()
        summary.addLayout(hero_row)
        summary.addWidget(self.overall_meter)
        summary.addWidget(self.breakdown_label)
        summary.addWidget(self.on_time_label)
        summary.addWidget(self.recent_label)
        summary.addStretch()
        trend = QVBoxLayout()
        trend.addWidget(self.chart_title)
        trend.addWidget(self.chart)
        trend.addStretch()
        top = QHBoxLayout()
        top.addLayout(summary, stretch=1)
        top.addSpacing(16)
        top.addLayout(trend, stretch=1)

        self.content = QWidget()
        content = QVBoxLayout(self.content)
        content.setContentsMargins(0, 0, 0, 0)
        content.addLayout(top)
        content.addWidget(self.projects_title)
        content.addWidget(rows_scroll, stretch=1)

        layout = QVBoxLayout(self)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.content, stretch=1)
        self.show_data({"overview": {}, "projects": []})

    def show_data(self, data: dict) -> None:
        """Fill the panel from a /dashboard response."""
        overview, projects = data.get("overview", {}), data.get("projects", [])
        tasks = overview.get("tasks") or {"todo": 0, "in_progress": 0, "done": 0, "total": 0}
        has_work = bool(tasks["total"] or projects)
        self.empty_label.setVisible(not has_work)
        self.content.setVisible(has_work)

        percent = overview.get("percent_complete")
        if percent is None:  # an older server: work it out from the counts
            percent = round(tasks["done"] / tasks["total"] * 100, 1) if tasks["total"] else 0.0
        self.hero_label.setText(_percent(percent))
        self.hero_caption.setText(f"of {tasks['total']} tasks done")
        self.overall_meter.set_percent(percent)

        breakdown = (
            f"To do {tasks['todo']} · In progress {tasks['in_progress']} · Done {tasks['done']}"
        )
        subtasks = overview.get("subtasks") or {}
        if subtasks.get("total"):
            breakdown += f"\nSubtasks: {subtasks['done']} of {subtasks['total']} done"
        self.breakdown_label.setText(breakdown)

        on_time, late = overview.get("completed_on_time"), overview.get("completed_late")
        judged = (on_time or 0) + (late or 0)
        if on_time is None or not judged:
            self.on_time_label.setText("On time: no finished tasks with a deadline yet")
        else:
            share = round(on_time / judged * 100)
            self.on_time_label.setText(
                f"On time: {on_time} of {judged} finished tasks with a deadline ({share}%)"
            )

        recent_bits = [f"Finished in the last 7 days: {overview.get('completed_recently', 0)}"]
        recent_bits.append(f"Overdue: {overview.get('overdue', 0)}")
        recent_bits.append(f"Unassigned: {overview.get('unassigned_open', 0)}")
        recent_bits.append(
            f"Projects: {overview.get('active_projects', 0)} active, "
            f"{overview.get('completed_projects', 0)} completed"
        )
        self.recent_label.setText(" · ".join(recent_bits))

        weeks = overview.get("completed_by_week") or []
        self.chart.set_weeks(weeks)
        self.chart_title.setVisible(bool(weeks))
        self.chart.setVisible(bool(weeks))

        for row in self.project_rows:
            self._rows_layout.removeWidget(row)
            row.deleteLater()
        self.project_rows = [ProjectRow(project) for project in projects]
        for index, row in enumerate(self.project_rows):
            # Apply the theme's stylesheet (its font sizes) before the row is
            # measured; measured with the default font, rows came out too
            # short and their text overlapped.
            row.ensurePolished()
            for child in row.findChildren(QWidget):
                child.ensurePolished()
            self._rows_layout.insertWidget(index, row)
        self.projects_title.setVisible(bool(projects))
