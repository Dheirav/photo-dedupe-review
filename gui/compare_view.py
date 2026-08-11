"""Side-by-side comparison with synchronised zoom and pan.

Stacked thumbnails are fine for spotting that two files are duplicates, but not
for deciding *which* copy to keep -- that needs pixels at full size, on the same
part of the image, at the same magnification.  Every pane here shares one
transform, so scrolling or zooming one moves all of them together.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.models import Decision, DuplicateGroup, GroupMember, MediaKind
from core.report import human_bytes

MIN_SCALE = 0.02
MAX_SCALE = 40.0


class _Pane(QGraphicsView):
    """One image, plus the mouse handling that drives the shared transform."""

    zoomed = Signal(float, object)   # factor, cursor position in scene coords
    panned = Signal(object)          # QPointF top-left in scene coords

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.item: QGraphicsPixmapItem | None = None

        self.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setResizeAnchor(QGraphicsView.NoAnchor)
        self.setBackgroundBrush(Qt.black)
        self.setAlignment(Qt.AlignCenter)

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._scene.clear()
        self.item = None
        if pixmap is None or pixmap.isNull():
            placeholder = self._scene.addText("no preview")
            placeholder.setDefaultTextColor(Qt.gray)
            return
        self.item = self._scene.addPixmap(pixmap)
        self._scene.setSceneRect(pixmap.rect())

    def wheelEvent(self, event) -> None:
        # Zoom is broadcast so every pane magnifies about the same point.
        factor = 1.25 if event.angleDelta().y() > 0 else 1 / 1.25
        self.zoomed.emit(factor, self.mapToScene(event.position().toPoint()))
        event.accept()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        if self.signalsBlocked():
            return
        self.panned.emit(self.mapToScene(self.viewport().rect().topLeft()))

    def apply_zoom(self, factor: float, anchor) -> None:
        """Scale about ``anchor`` (scene coords), keeping it under the cursor."""
        current = self.transform().m11()
        target = current * factor
        if target < MIN_SCALE or target > MAX_SCALE:
            return
        before = self.mapFromScene(anchor)
        self.scale(factor, factor)
        after = self.mapFromScene(anchor)
        delta = after - before
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + delta.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + delta.y())

    def scroll_to_scene(self, top_left) -> None:
        point = self.mapFromScene(top_left)
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + point.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + point.y())

    def reset_view(self) -> None:
        self.resetTransform()
        if self.item is not None:
            self.fitInView(self.item, Qt.KeepAspectRatio)

    @property
    def scale_factor(self) -> float:
        return self.transform().m11()


def _full_pixmap(path: Path, kind: MediaKind) -> QPixmap | None:
    """Load at full resolution -- the point of this view is to see detail."""
    if kind is MediaKind.VIDEO:
        from core.video import extract_middle_frame

        frame = extract_middle_frame(path)
        if frame is None:
            return None
        try:
            from PIL.ImageQt import ImageQt

            return QPixmap.fromImage(QImage(ImageQt(frame)).copy())
        except Exception:
            return None

    reader = QImageReader(str(path))
    reader.setAutoTransform(True)     # respect EXIF orientation, as viewers do
    image = reader.read()
    if not image.isNull():
        return QPixmap.fromImage(image)
    try:
        from PIL import Image, ImageOps
        from PIL.ImageQt import ImageQt

        with Image.open(path) as img:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            return QPixmap.fromImage(QImage(ImageQt(img.convert("RGB"))).copy())
    except Exception:
        return None


class CompareDialog(QDialog):
    """Every file in a group, side by side, sharing one zoom and pan."""

    decisions_changed = Signal()

    def __init__(self, group: DuplicateGroup, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Compare — group {group.group_id}")
        self.resize(1400, 860)
        self.group = group
        self.panes: list[_Pane] = []
        self._syncing = False

        layout = QVBoxLayout(self)

        hint = QLabel(
            "Scroll to zoom, drag to pan — all panes move together. "
            "Decisions made here apply to the group."
        )
        hint.setStyleSheet("color: #999;")
        layout.addWidget(hint)

        columns = QHBoxLayout()
        columns.setSpacing(8)
        for member in group.members:
            columns.addWidget(self._build_column(member), stretch=1)
        layout.addLayout(columns, stretch=1)

        controls = QHBoxLayout()
        fit = QPushButton("Fit")
        fit.clicked.connect(self.fit_all)
        actual = QPushButton("100%")
        actual.clicked.connect(self.actual_size)
        self.sync_box = QCheckBox("Synchronise zoom and pan")
        self.sync_box.setChecked(True)
        controls.addWidget(fit)
        controls.addWidget(actual)
        controls.addWidget(self.sync_box)
        controls.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        controls.addWidget(close)
        layout.addLayout(controls)

        self.fit_all()

    def _build_column(self, member: GroupMember) -> QWidget:
        column = QWidget()
        box = QVBoxLayout(column)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)

        media = member.file
        title = QLabel(media.name)
        title.setStyleSheet("font-weight: 600;")
        title.setWordWrap(True)
        box.addWidget(title)

        facts = [human_bytes(media.size)]
        if media.width and media.height:
            facts.append(f"{media.width}×{media.height}")
        if media.path == self.group.recommended_keep:
            facts.append("★ recommended")
        subtitle = QLabel(" · ".join(facts))
        subtitle.setStyleSheet("color: #bbb; font-size: 12px;")
        box.addWidget(subtitle)

        pane = _Pane()
        pane.set_pixmap(_full_pixmap(media.path, media.kind))
        pane.zoomed.connect(self._on_zoom)
        pane.panned.connect(self._on_pan)
        self.panes.append(pane)
        box.addWidget(pane, stretch=1)

        buttons = QHBoxLayout()
        keep = QPushButton("Keep")
        delete = QPushButton("Delete")
        keep.clicked.connect(lambda _=False, m=member: self._decide(m, Decision.KEEP))
        delete.clicked.connect(lambda _=False, m=member: self._decide(m, Decision.DELETE))
        buttons.addWidget(keep)
        buttons.addWidget(delete)
        box.addLayout(buttons)

        return column

    def _decide(self, member: GroupMember, decision: Decision) -> None:
        member.decision = Decision.UNDECIDED if member.decision is decision else decision
        self.decisions_changed.emit()

    # --- synchronised view ----------------------------------------------

    def _on_zoom(self, factor: float, anchor) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            targets = self.panes if self.sync_box.isChecked() else [self.sender()]
            for pane in targets:
                pane.apply_zoom(factor, anchor)
        finally:
            self._syncing = False

    def _on_pan(self, top_left) -> None:
        if self._syncing or not self.sync_box.isChecked():
            return
        source = self.sender()
        self._syncing = True
        try:
            for pane in self.panes:
                if pane is source:
                    continue
                pane.blockSignals(True)
                pane.scroll_to_scene(top_left)
                pane.blockSignals(False)
        finally:
            self._syncing = False

    def fit_all(self) -> None:
        for pane in self.panes:
            pane.reset_view()

    def actual_size(self) -> None:
        for pane in self.panes:
            pane.resetTransform()
