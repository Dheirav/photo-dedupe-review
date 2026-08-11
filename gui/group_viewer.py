"""Per-file review cards: thumbnail, metadata, and the Keep/Delete buttons.

Every card starts with neither button selected.  There is no code path here
that sets a decision without a user action.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.models import Decision, DuplicateGroup, GroupMember
from core.report import human_bytes

from .input_config import InputConfig
from .thumbnails import THUMBNAIL_SIZE, ThumbnailLoader


class FileCard(QFrame):
    """One file inside a group."""

    decision_changed = Signal(object, object, object)  # member, new, previous
    navigate = Signal(str)                             # next_group / prev_group / ...
    focus_requested = Signal(object)                   # this FileCard

    def __init__(
        self,
        member: GroupMember,
        *,
        is_recommended: bool,
        config: InputConfig,
        position: int = 1,
        token: str = "",
        reason: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._reason = reason
        self.member = member
        self.config = config
        self.is_focused = False
        self.position = position
        self.token = token
        self.setFrameShape(QFrame.StyledPanel)
        self.setObjectName("fileCard")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(16)

        self.thumbnail_label = QLabel()
        self.thumbnail_label.setFixedSize(THUMBNAIL_SIZE, THUMBNAIL_SIZE)
        self.thumbnail_label.setAlignment(Qt.AlignCenter)
        self.thumbnail_label.setStyleSheet("background: #1e1e1e; border-radius: 4px;")
        # Filled in later by GroupViewer via set_thumbnail; decoding here would
        # freeze the UI on every group change.
        self.thumbnail_label.setText("loading…")
        layout.addWidget(self.thumbnail_label)

        info = QVBoxLayout()
        info.setSpacing(4)

        name = QLabel(f"{position}.  {member.file.name}")
        name.setStyleSheet("font-weight: 600; font-size: 14px;")
        name.setWordWrap(True)
        info.addWidget(name)

        path_label = QLabel(str(member.file.path.parent))
        path_label.setStyleSheet("color: #999; font-size: 11px;")
        path_label.setWordWrap(True)
        info.addWidget(path_label)

        for line in self._metadata_lines(member):
            label = QLabel(line)
            label.setStyleSheet("color: #bbb; font-size: 12px;")
            info.addWidget(label)

        if is_recommended:
            reason = getattr(self, "_reason", "")
            text = "★ Recommended to keep"
            if reason:
                text += f" — {reason}"
            badge = QLabel(text)
            badge.setStyleSheet(
                "color: #e0b341; font-size: 12px; font-weight: 600; padding-top: 4px;"
            )
            badge.setToolTip(
                "Informational only. This app never chooses for you — "
                "you must still click Keep or Delete."
            )
            info.addWidget(badge)

        info.addStretch(1)

        buttons = QHBoxLayout()
        self.keep_button = QPushButton(f"Keep  ({config.key_for('keep')})")
        self.delete_button = QPushButton(f"Delete  ({config.key_for('delete')})")
        for button in (self.keep_button, self.delete_button):
            button.setCheckable(True)
            button.setAutoExclusive(False)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.keep_button.clicked.connect(lambda: self.set_decision(Decision.KEEP))
        self.delete_button.clicked.connect(lambda: self.set_decision(Decision.DELETE))
        buttons.addWidget(self.keep_button)
        buttons.addWidget(self.delete_button)
        info.addLayout(buttons)

        layout.addLayout(info, stretch=1)
        self.refresh()

    def set_thumbnail(self, pixmap: QPixmap) -> None:
        """Called on the GUI thread once the loader has produced an image."""
        scaled = pixmap.scaled(
            THUMBNAIL_SIZE, THUMBNAIL_SIZE, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        self.thumbnail_label.setPixmap(scaled)

    def mark_no_preview(self) -> None:
        if self.thumbnail_label.pixmap() is None or self.thumbnail_label.pixmap().isNull():
            self.thumbnail_label.setText("no preview")

    @staticmethod
    def _metadata_lines(member: GroupMember) -> list[str]:
        media = member.file
        lines = [f"Size: {human_bytes(media.size)}"]
        if media.width and media.height:
            lines.append(f"Dimensions: {media.width} × {media.height}")
        if media.duration:
            lines.append(f"Duration: {media.duration:.1f}s")
        from datetime import datetime

        lines.append(
            "Modified: " + datetime.fromtimestamp(media.mtime).strftime("%Y-%m-%d %H:%M")
        )
        camera = media.exif.get("Model")
        if camera:
            lines.append(f"Camera: {camera}")
        return lines

    def set_decision(self, decision: Decision) -> None:
        """Toggle: clicking the already-active choice returns to undecided."""
        previous = self.member.decision
        if self.member.decision is decision:
            self.member.decision = Decision.UNDECIDED
        else:
            self.member.decision = decision
        self.refresh()
        self.decision_changed.emit(self.member, self.member.decision, previous)

    def set_focused(self, focused: bool) -> None:
        """Mark this card as the one the keyboard is aimed at."""
        if self.is_focused == focused:
            return
        self.is_focused = focused
        self.refresh()

    def refresh(self) -> None:
        decision = self.member.decision
        self.keep_button.setChecked(decision is Decision.KEEP)
        self.delete_button.setChecked(decision is Decision.DELETE)

        border = {
            Decision.KEEP: "#3d8b40",
            Decision.DELETE: "#b5443c",
            Decision.UNDECIDED: "#4a4a4a",
        }[decision]
        # Without a visible marker, Keep/Delete keystrokes land on an invisible
        # cursor: the user cannot tell which file they are about to decide on.
        if self.is_focused:
            style = (
                f"#fileCard {{ border: 3px solid {border}; border-left: 8px solid #5a9fd4; "
                f"border-radius: 6px; background: rgba(90, 159, 212, 0.10); }}"
            )
        else:
            style = f"#fileCard {{ border: 2px solid {border}; border-radius: 6px; }}"
        self.setStyleSheet(style)
        self.keep_button.setStyleSheet(
            "background: #3d8b40; color: white; font-weight: 600;"
            if decision is Decision.KEEP else ""
        )
        self.delete_button.setStyleSheet(
            "background: #b5443c; color: white; font-weight: 600;"
            if decision is Decision.DELETE else ""
        )

    # --- mouse gestures -------------------------------------------------

    def _dispatch(self, gesture: str) -> bool:
        action = self.config.action_for_gesture(gesture)
        if action is None:
            return False
        if action == "keep":
            self.set_decision(Decision.KEEP)
        elif action == "delete":
            self.set_decision(Decision.DELETE)
        else:
            self.navigate.emit(action)
        return True

    def mousePressEvent(self, event) -> None:
        # Keep mouse and keyboard in agreement about the current file.
        self.focus_requested.emit(self)
        button = event.button()
        modifiers = event.modifiers()
        gesture = None
        if button == Qt.LeftButton:
            if modifiers & Qt.ShiftModifier:
                gesture = "shift_left_click"
            elif modifiers & Qt.ControlModifier:
                gesture = "ctrl_left_click"
            else:
                gesture = "left_click"
        elif button == Qt.RightButton:
            gesture = "right_click"
        elif button == Qt.MiddleButton:
            gesture = "middle_click"

        if gesture and self._dispatch(gesture):
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if self._dispatch("double_click"):
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class GroupViewer(QScrollArea):
    """Scrollable stack of :class:`FileCard` widgets for one group."""

    decision_changed = Signal(object, object, object)
    navigate = Signal(str)
    bulk_applied = Signal(object)   # core.bulk.BulkOutcome

    def __init__(
        self,
        config: InputConfig,
        *,
        loader: ThumbnailLoader | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.group: DuplicateGroup | None = None
        self.cards: list[FileCard] = []
        self._focus_index = 0
        # A generation counter makes stale results identifiable: flicking
        # through groups quickly leaves loads in flight for groups already gone.
        self._generation = 0
        self._pending: dict[str, FileCard] = {}

        self.loader = loader if loader is not None else ThumbnailLoader(parent=self)
        self.loader.ready.connect(self._on_thumbnail)

        self.setWidgetResizable(True)
        self._container = QWidget()
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(12, 12, 12, 12)
        self._layout.setSpacing(12)
        self._layout.addStretch(1)
        self.setWidget(self._container)

    def clear(self) -> None:
        # Drop any in-flight thumbnails first: their target widgets are about to
        # be destroyed.
        for token in self._pending:
            self.loader.cancel(token)
        self._pending.clear()
        self._generation += 1

        for card in self.cards:
            card.setParent(None)
            card.deleteLater()
        self.cards = []
        self.group = None

    def show_group(self, group: DuplicateGroup | None) -> None:
        self.clear()
        self.group = group
        self._focus_index = 0
        if group is None:
            return

        generation = self._generation
        for position, member in enumerate(group.members, start=1):
            token = f"{generation}:{group.group_id}:{position}"
            card = FileCard(
                member,
                is_recommended=member.path == group.recommended_keep,
                config=self.config,
                position=position,
                token=token,
                reason=group.recommendation_reason,
                parent=self._container,
            )
            card.decision_changed.connect(self.decision_changed.emit)
            card.navigate.connect(self.navigate.emit)
            card.focus_requested.connect(self._on_focus_requested)
            self._layout.insertWidget(self._layout.count() - 1, card)
            self.cards.append(card)

            self._pending[token] = card
            self.loader.request(
                token, member.file.path, member.file.kind,
                member.file.size, member.file.mtime,
            )

        self._apply_focus()

    def _on_thumbnail(self, token: str, pixmap) -> None:
        card = self._pending.pop(token, None)
        if card is None:
            return  # Belongs to a group the user has already left.
        card.set_thumbnail(pixmap)

    def refresh(self) -> None:
        for card in self.cards:
            card.refresh()
        self._apply_focus()

    def keep_nth(self, position: int) -> bool:
        """Keep the ``position``-th file (1-based) and mark the rest delete.

        Returns False when the number does not name a file in this group.
        """
        if self.group is None or not (1 <= position <= len(self.cards)):
            return False
        keeper = self.cards[position - 1].member.path
        from core import bulk

        outcome = bulk.keep_one(self.group, keeper)
        self.refresh()
        if outcome.changes:
            self.bulk_applied.emit(outcome)
        return True

    def apply_recommendation(self) -> bool:
        """Keep the ★ file and mark the rest delete.  False if none is set."""
        if self.group is None or self.group.recommended_keep is None:
            return False
        from core import bulk

        outcome = bulk.apply_recommendation(self.group)
        self.refresh()
        if outcome.changes:
            self.bulk_applied.emit(outcome)
        return True

    def delete_group(self) -> bool:
        """Mark every file in this group for deletion.  False if no group."""
        if self.group is None or not self.group.members:
            return False
        from core import bulk

        outcome = bulk.delete_group(self.group)
        self.refresh()
        if outcome.changes:
            self.bulk_applied.emit(outcome)
        return True

    # --- keyboard flow --------------------------------------------------

    @property
    def focused_card(self) -> FileCard | None:
        if not self.cards:
            return None
        self._focus_index = max(0, min(self._focus_index, len(self.cards) - 1))
        return self.cards[self._focus_index]

    def apply_to_focused(self, decision: Decision) -> None:
        """Apply a decision via keyboard, then move focus to the next card."""
        card = self.focused_card
        if card is None:
            return
        card.set_decision(decision)
        if self._focus_index < len(self.cards) - 1:
            self._focus_index += 1
            self._apply_focus()
            self._highlight_focus()

    def _on_focus_requested(self, card: FileCard) -> None:
        if card in self.cards:
            self._focus_index = self.cards.index(card)
            self._apply_focus()

    def _apply_focus(self) -> None:
        """Exactly one card carries the focus marker."""
        for index, card in enumerate(self.cards):
            card.set_focused(index == self._focus_index)

    def focus_next(self) -> None:
        if not self.cards:
            return
        self._focus_index = (self._focus_index + 1) % len(self.cards)
        self._apply_focus()
        self._highlight_focus()

    def focus_previous(self) -> None:
        if not self.cards:
            return
        self._focus_index = (self._focus_index - 1) % len(self.cards)
        self._apply_focus()
        self._highlight_focus()

    def _highlight_focus(self) -> None:
        card = self.focused_card
        if card is not None:
            self.ensureWidgetVisible(card)
