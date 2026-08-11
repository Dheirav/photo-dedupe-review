"""Review Summary, Final Confirmation, and Input Settings dialogs.

The Final Confirmation dialog is the only place in the app that may pass
``confirmed=True`` into :mod:`core.deletion`.
"""

from __future__ import annotations

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QKeySequenceEdit,
    QSpinBox,
    QLabel,
    QMessageBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.deletion import DeletionPlan
from core.pipeline import default_workers
from core.models import Decision, DuplicateGroup
from core.report import human_bytes

from .input_config import (
    ACTION_LABELS,
    ACTIONS,
    GESTURE_LABELS,
    MAX_SCAN_WORKERS,
    MOUSE_GESTURES,
    InputConfig,
)


class ReviewSummaryDialog(QDialog):
    """Totals plus every file queued for deletion, with a way back to change them."""

    def __init__(self, groups: list[DuplicateGroup], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Review Summary")
        self.resize(760, 560)
        self.groups = groups
        self._go_back = False

        layout = QVBoxLayout(self)

        marked = [(g, m) for g in groups for m in g.decisions(Decision.DELETE)]
        kept = sum(len(g.decisions(Decision.KEEP)) for g in groups)
        undecided = sum(len(g.decisions(Decision.UNDECIDED)) for g in groups)
        total_bytes = sum(m.file.size for _, m in marked)

        heading = QLabel(
            f"<h3>{len(marked)} file(s) marked for deletion — "
            f"{human_bytes(total_bytes)}</h3>"
        )
        layout.addWidget(heading)

        stats = QLabel(
            f"Groups reviewed: {len(groups)}<br>"
            f"Marked <b>Keep</b>: {kept}<br>"
            f"Marked <b>Delete</b>: {len(marked)}<br>"
            f"Still undecided: {undecided}"
        )
        layout.addWidget(stats)

        if undecided:
            warning = QLabel(
                f"⚠ {undecided} file(s) have no decision yet. They will be left "
                f"untouched."
            )
            warning.setStyleSheet("color: #e0b341;")
            warning.setWordWrap(True)
            layout.addWidget(warning)

        tree = QTreeWidget()
        tree.setHeaderLabels(["File queued for deletion", "Size", "Group"])
        tree.setColumnWidth(0, 460)
        for group, member in marked:
            item = QTreeWidgetItem(
                [str(member.path), human_bytes(member.file.size), f"#{group.group_id}"]
            )
            tree.addTopLevelItem(item)
        layout.addWidget(tree, stretch=1)

        note = QLabel(
            "Nothing has been deleted yet. Go Back to change any decision, or "
            "Continue to reach the final confirmation."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #999;")
        layout.addWidget(note)

        buttons = QDialogButtonBox()
        back_button = buttons.addButton("Go Back and Edit", QDialogButtonBox.RejectRole)
        continue_button = buttons.addButton("Continue…", QDialogButtonBox.AcceptRole)
        continue_button.setEnabled(bool(marked))
        back_button.clicked.connect(self._on_back)
        continue_button.clicked.connect(self.accept)
        layout.addWidget(buttons)

    def _on_back(self) -> None:
        self._go_back = True
        self.reject()

    @property
    def wants_edit(self) -> bool:
        return self._go_back


class FinalConfirmationDialog(QDialog):
    """The last gate before anything is sent to the Recycle Bin."""

    def __init__(self, plan: DeletionPlan, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Final Confirmation")
        self.resize(680, 460)
        self.plan = plan

        layout = QVBoxLayout(self)

        heading = QLabel(
            f"<h3>Move {plan.file_count} file(s) to the Recycle Bin?</h3>"
        )
        layout.addWidget(heading)

        detail = QLabel(
            f"<b>{plan.file_count}</b> file(s) across <b>{plan.group_count}</b> group(s)<br>"
            f"<b>{human_bytes(plan.total_bytes)}</b> of space will be reclaimed"
        )
        layout.addWidget(detail)

        # The keeper promise is conditional now that a group can be deleted
        # outright, so state which case this plan actually is rather than
        # reassuring the user about something that is not true of it.
        if plan.emptied_groups:
            keeper_note = (
                f"<b>{len(plan.emptied_groups)} group(s) will keep no copy</b> "
                f"(group {', '.join(str(g) for g in plan.emptied_groups[:10])}"
                + (", …" if len(plan.emptied_groups) > 10 else "")
                + "). Every other group keeps at least one file."
            )
        else:
            keeper_note = "Every group keeps at least one file."

        reassurance = QLabel(
            "These files are moved to your <b>Recycle Bin / Trash</b>. They are "
            "<b>not</b> permanently deleted, and you can restore them from there. "
            + keeper_note
        )
        reassurance.setWordWrap(True)
        border = "#b5443c" if plan.emptied_groups else "#3d8b40"
        background = "#33231f" if plan.emptied_groups else "#24331f"
        reassurance.setStyleSheet(
            f"background: {background}; border: 1px solid {border}; "
            "border-radius: 4px; padding: 8px;"
        )
        layout.addWidget(reassurance)

        tree = QTreeWidget()
        tree.setHeaderLabels(["Path"])
        for path in plan.paths:
            tree.addTopLevelItem(QTreeWidgetItem([str(path)]))
        layout.addWidget(tree, stretch=1)

        self.acknowledge = QCheckBox(
            f"I have reviewed these {plan.file_count} file(s) and want to move them "
            f"to the Recycle Bin"
        )
        layout.addWidget(self.acknowledge)

        buttons = QDialogButtonBox()
        buttons.addButton("Cancel", QDialogButtonBox.RejectRole)
        self.proceed_button = buttons.addButton("Proceed", QDialogButtonBox.AcceptRole)
        self.proceed_button.setEnabled(False)
        self.proceed_button.setStyleSheet("font-weight: 600;")
        self.acknowledge.toggled.connect(self.proceed_button.setEnabled)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def confirmed(self) -> bool:
        """True only when the box was ticked *and* Proceed was clicked."""
        return self.result() == QDialog.Accepted and self.acknowledge.isChecked()


class InputSettingsDialog(QDialog):
    """Rebind keyboard shortcuts and mouse gestures."""

    def __init__(self, config: InputConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Input Settings")
        self.resize(520, 460)
        self.config = config

        layout = QVBoxLayout(self)

        keys_box = QGroupBox("Keyboard shortcuts")
        keys_form = QFormLayout(keys_box)
        self._key_edits: dict[str, QKeySequenceEdit] = {}
        for action in ACTIONS:
            edit = QKeySequenceEdit(QKeySequence(config.key_for(action)))
            self._key_edits[action] = edit
            keys_form.addRow(ACTION_LABELS[action], edit)
        layout.addWidget(keys_box)

        mouse_box = QGroupBox("Mouse gestures (on a review card)")
        mouse_form = QFormLayout(mouse_box)
        self._mouse_combos: dict[str, QComboBox] = {}
        for action in ACTIONS:
            combo = QComboBox()
            for gesture in MOUSE_GESTURES:
                combo.addItem(GESTURE_LABELS[gesture], gesture)
            current = combo.findData(config.gesture_for(action))
            combo.setCurrentIndex(max(0, current))
            self._mouse_combos[action] = combo
            mouse_form.addRow(ACTION_LABELS[action], combo)
        layout.addWidget(mouse_box)

        self.auto_advance = QCheckBox(
            "Automatically move to the next group once every file is decided"
        )
        self.auto_advance.setChecked(config.auto_advance)
        layout.addWidget(self.auto_advance)

        speed_box = QGroupBox("Scan performance")
        speed_form = QFormLayout(speed_box)
        self.scan_workers = QSpinBox()
        self.scan_workers.setRange(0, MAX_SCAN_WORKERS)
        self.scan_workers.setSpecialValueText(f"Automatic ({default_workers()} threads)")
        self.scan_workers.setValue(config.scan_workers)
        self.scan_workers.setToolTip(
            "Threads used to read and hash files. Automatic suits most machines. "
            "Raise it for a fast SSD, lower it if scanning makes the machine "
            "sluggish or you are scanning a network drive."
        )
        speed_form.addRow("Hashing threads", self.scan_workers)
        layout.addWidget(speed_box)

        layout.addStretch(1)

        buttons = QDialogButtonBox()
        reset = buttons.addButton("Restore Defaults", QDialogButtonBox.ResetRole)
        buttons.addButton("Cancel", QDialogButtonBox.RejectRole)
        buttons.addButton("Save", QDialogButtonBox.AcceptRole)
        reset.clicked.connect(self._restore_defaults)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _restore_defaults(self) -> None:
        defaults = InputConfig()
        for action in ACTIONS:
            self._key_edits[action].setKeySequence(QKeySequence(defaults.key_for(action)))
            combo = self._mouse_combos[action]
            combo.setCurrentIndex(max(0, combo.findData(defaults.gesture_for(action))))
        self.auto_advance.setChecked(defaults.auto_advance)
        self.scan_workers.setValue(defaults.scan_workers)

    def result_config(self) -> InputConfig:
        keys = {
            action: self._key_edits[action].keySequence().toString()
            for action in ACTIONS
        }
        mouse = {
            action: self._mouse_combos[action].currentData()
            for action in ACTIONS
        }
        return InputConfig(
            keys=keys, mouse=mouse,
            auto_advance=self.auto_advance.isChecked(),
            scan_workers=self.scan_workers.value(),
        )

    def _on_accept(self) -> None:
        candidate = self.result_config()
        empty = [ACTION_LABELS[a] for a in ACTIONS if not candidate.keys.get(a)]
        if empty:
            QMessageBox.warning(
                self, "Missing shortcut",
                "These actions have no shortcut assigned:\n  " + "\n  ".join(empty),
            )
            return
        problems = candidate.conflicts()
        if problems:
            QMessageBox.warning(
                self, "Conflicting bindings",
                "Please resolve these conflicts:\n\n  " + "\n  ".join(problems),
            )
            return
        self.config = candidate
        self.accept()


class DeletionResultDialog(QMessageBox):
    """Reports what actually happened after the trash operation."""

    def __init__(self, outcome, log_path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Deletion Complete")
        self.setIcon(QMessageBox.Warning if outcome.failed else QMessageBox.Information)
        text = (
            f"Moved {outcome.success_count} file(s) to the Recycle Bin, "
            f"freeing {human_bytes(outcome.bytes_freed)}."
        )
        if getattr(outcome, "cancelled", False):
            text += "\n\nStopped early — the remaining files were left untouched."
        self.setText(text)
        details = [f"Logged to: {log_path}"]
        if outcome.failed:
            details.append(f"\n{len(outcome.failed)} file(s) could not be deleted:")
            details += [f"  {path}: {error}" for path, error in outcome.failed]
            self.setInformativeText(f"{len(outcome.failed)} file(s) failed — see details.")
        self.setDetailedText("\n".join(details))
