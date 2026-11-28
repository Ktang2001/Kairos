"""Page pictures: two versions of a document, page by page, side by side (2026-11-28).

The server turns each version into a PDF with LibreOffice
(server/services/document_pages.py); this draws each page of both next to
each other, exactly as they print, and outlines in red the areas that look
different (``changed_regions``). Images are shown the same way, as one page.

The outlines compare the two pictures square by square, so they are a guide
to where to look: when added text pushes the rest of a page down, everything
below it is outlined too. The side-by-side view gives the exact wording and
formatting changes.
"""

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QGridLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

#: How wide each page is drawn, in pixels.
PAGE_WIDTH = 520
#: Pages drawn per version, at most (a long report would take a while).
MAX_PAGES = 40
#: The size, in pixels, of the squares the two pictures are compared in.
CELL = 12
#: How different (summed over red, green and blue, 0-765) a square's average
#: colour must be to count as changed. Two renders of the same page are equal.
TOLERANCE = 24
OUTLINE = QColor("#e53935")


def changed_regions(
    a: QImage, b: QImage, cell: int = CELL, tolerance: int = TOLERANCE
) -> list[QRect]:
    """The areas where picture ``b`` looks different from ``a``, in ``a``'s
    pixels. ``b`` is stretched to ``a``'s size first. Neighbouring changed
    squares (up to one apart) are joined into one area."""
    if a.isNull() or b.isNull() or a.width() < 1 or a.height() < 1:
        return []
    width, height = a.width(), a.height()
    columns, rows = max(1, width // cell), max(1, height // cell)
    keep = Qt.AspectRatioMode.IgnoreAspectRatio
    smooth = Qt.TransformationMode.SmoothTransformation
    small_a = a.scaled(columns, rows, keep, smooth).convertToFormat(QImage.Format.Format_RGB32)
    small_b = b.scaled(columns, rows, keep, smooth).convertToFormat(QImage.Format.Format_RGB32)

    changed: set[tuple[int, int]] = set()
    for y in range(rows):
        for x in range(columns):
            ca, cb = small_a.pixelColor(x, y), small_b.pixelColor(x, y)
            difference = (
                abs(ca.red() - cb.red()) + abs(ca.green() - cb.green()) + abs(ca.blue() - cb.blue())
            )
            if difference > tolerance:
                changed.add((x, y))

    cell_w, cell_h = width / columns, height / rows
    regions = []
    while changed:
        stack = [changed.pop()]
        xs, ys = [], []
        while stack:
            x, y = stack.pop()
            xs.append(x)
            ys.append(y)
            for dx in (-2, -1, 0, 1, 2):
                for dy in (-2, -1, 0, 1, 2):
                    neighbour = (x + dx, y + dy)
                    if neighbour in changed:
                        changed.remove(neighbour)
                        stack.append(neighbour)
        left, top = int(min(xs) * cell_w), int(min(ys) * cell_h)
        right, bottom = int((max(xs) + 1) * cell_w), int((max(ys) + 1) * cell_h)
        regions.append(QRect(left, top, right - left, bottom - top))
    return sorted(regions, key=lambda r: (r.top(), r.left()))


def pdf_pages(path: str, width: int = PAGE_WIDTH, limit: int = MAX_PAGES) -> list[QImage]:
    """The first ``limit`` pages of a PDF as pictures ``width`` pixels wide."""
    document = QPdfDocument()
    if document.load(path) != QPdfDocument.Error.None_:
        return []
    pages = []
    for page in range(min(document.pageCount(), limit)):
        size = document.pagePointSize(page)
        if size.width() <= 0:
            continue
        height = round(width * size.height() / size.width())
        image = document.render(page, QSize(width, height))
        if not image.isNull():
            # PDF pages may be transparent: put them on white paper.
            paper = QImage(image.size(), QImage.Format.Format_RGB32)
            paper.fill(Qt.GlobalColor.white)
            painter = QPainter(paper)
            painter.drawImage(0, 0, image)
            painter.end()
            pages.append(paper)
    document.close()
    return pages


def image_page(path: str, width: int = PAGE_WIDTH) -> list[QImage]:
    """A picture file as one "page", at most ``width`` pixels wide."""
    image = QImage(path)
    if image.isNull():
        return []
    if image.width() > width:
        image = image.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
    return [image]


def _outlined(image: QImage, regions: list[QRect], scale: float) -> QPixmap:
    """``image`` with ``regions`` (scaled by ``scale``) outlined."""
    pixmap = QPixmap.fromImage(image)
    if regions:
        painter = QPainter(pixmap)
        painter.setPen(QPen(OUTLINE, 2))
        for region in regions:
            painter.drawRect(
                QRect(
                    round(region.left() * scale) - 2,
                    round(region.top() * scale) - 2,
                    round(region.width() * scale) + 4,
                    round(region.height() * scale) + 4,
                )
            )
        painter.end()
    return pixmap


class PageCompareView(QScrollArea):
    """Both versions' pages side by side, changes outlined."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.message_label = QLabel()
        self.message_label.setWordWrap(True)
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._content = QWidget()
        self._outer = QVBoxLayout(self._content)
        self._outer.addWidget(self.message_label)
        self._grid = QGridLayout()
        self._outer.addLayout(self._grid)
        self._outer.addStretch()
        self.setWidget(self._content)
        #: (page number, label text, changed areas) for each page shown -- for tests.
        self.pages: list[tuple[int, str, int]] = []
        self.current_title = "Current version"
        self.incoming_title = "Incoming version"

    def set_titles(self, current: str, incoming: str) -> None:
        """What the two columns are called ("Current version", "Max's version")."""
        self.current_title, self.incoming_title = current, incoming

    def set_message(self, text: str) -> None:
        """Show only ``text`` (loading, or why there are no pictures)."""
        self._clear()
        self.message_label.setText(text)
        self.message_label.setVisible(bool(text))

    def _clear(self) -> None:
        self.pages = []
        while self._grid.count():
            item = self._grid.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def show_pdfs(self, current: str, incoming: str) -> None:
        """Draw two PDFs' pages ("" for a version that doesn't exist)."""
        self.show_pages(
            pdf_pages(current) if current else [], pdf_pages(incoming) if incoming else []
        )

    def show_images(self, current: str, incoming: str) -> None:
        """Draw two picture files ("" for a version that doesn't exist)."""
        self.show_pages(
            image_page(current) if current else [], image_page(incoming) if incoming else []
        )

    def show_pages(self, current: list[QImage], incoming: list[QImage]) -> None:
        """Draw pages side by side, outlining what differs."""
        self._clear()
        if not current and not incoming:
            self.set_message("There are no pages to show.")
            return
        self.message_label.setVisible(False)
        for column, title in enumerate((self.current_title, self.incoming_title), start=1):
            header = QLabel(title)
            header.setStyleSheet("font-weight: 600;")
            self._grid.addWidget(header, 0, column)
        for index in range(max(len(current), len(incoming))):
            a = current[index] if index < len(current) else None
            b = incoming[index] if index < len(incoming) else None
            regions: list[QRect] = []
            if a is not None and b is not None:
                regions = changed_regions(a, b)
                status = "changed" if regions else "same"
            else:
                status = "only in " + (self.current_title if a is not None else self.incoming_title)
            text = f"Page {index + 1}\n{status}"
            self.pages.append((index + 1, status, len(regions)))
            label = QLabel(text)
            label.setAlignment(Qt.AlignmentFlag.AlignTop)
            self._grid.addWidget(label, index + 1, 0)
            for column, image in enumerate((a, b), start=1):
                cell = QLabel()
                cell.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
                if image is None:
                    cell.setText("(no such page in this version)")
                else:
                    scale = 1.0 if column == 1 or a is None else image.width() / a.width()
                    cell.setPixmap(_outlined(image, regions, scale))
                self._grid.addWidget(cell, index + 1, column)
        limit_hit = len(current) >= MAX_PAGES or len(incoming) >= MAX_PAGES
        if limit_hit:
            self.message_label.setText(
                f"Only the first {MAX_PAGES} pages are shown. Open both versions to see the rest."
            )
            self.message_label.setVisible(True)
