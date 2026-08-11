"""Main window: folder picker, group list, review panel, filters and search.

All decision state lives on the :class:`core.models.DuplicateGroup` objects;
this window only reads and displays it.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QStatusBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import bulk
from core import report as report_module
from core import session as session_module
from core.deletion import DeletionRefused, build_plan, execute_plan
from core.models import Decision, DuplicateGroup, MatchKind, ScanResult
from core.pipeline import default_workers
from core.report import human_bytes

from . import input_config
from .dialogs import (
    DeletionResultDialog,
    FinalConfirmationDialog,
    InputSettingsDialog,
    ReviewSummaryDialog,
)
from .compare_view import CompareDialog
from .group_viewer import GroupViewer
from .thumbnails import ThumbnailLoader
from .worker import DeletionWorker, ScanWorker

FILTERS = [
    ("All groups", None),
    ("Exact duplicates", MatchKind.EXACT),
    ("Similar images", MatchKind.PERCEPTUAL),
    ("Similar videos", MatchKind.VIDEO_FRAME),
]

# (label, key) -- how the group list is ordered.
SORTS = [
    ("Most space wasted", "waste"),
    ("Most files", "count"),
    ("Lowest confidence first", "confidence"),
    ("Highest confidence first", "confidence_desc"),
    ("Folder path", "path"),
]

# (label, lower, upper) -- confidence bands.  Lower bound inclusive; upper bound
# exclusive unless it is 1.0, so a band never claims a group the band above it
# also shows.  Two ways to work a library: start at "certain" to clear the
# obvious wins fast, or start at the bottom band, which is where a false
# positive lives if there is one.
CONFIDENCE_FILTERS = [
    ("Any confidence", 0.0, 1.0),
    ("Certain (1.00)", 1.0, 1.0),
    ("High (0.90 and up)", 0.90, 1.0),
    ("Medium (0.70 – 0.90)", 0.70, 0.90),
    ("Low — check these (below 0.70)", 0.0, 0.70),
]

# Same-folder groups are the easy ones; groups spanning folders usually need
# thought about which copy is the "real" one.
LOCATION_FILTERS = [
    ("Any location", "any"),
    ("All files in one folder", "same"),
    ("Files across folders", "spanning"),
]

UNDO_DEPTH = 200


class MainWindow(QMainWindow):
    """The application's only window."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Media Duplicate Review")
        self.resize(1360, 860)

        self.config = input_config.load()
        self.scan_result: ScanResult | None = None
        self.groups: list[DuplicateGroup] = []
        self.visible_groups: list[DuplicateGroup] = []
        self.current_index = -1
        self.worker: ScanWorker | None = None
        self.deletion_worker: DeletionWorker | None = None
        self.selected_folder: Path | None = None
        self.scan_root: Path | None = None
        self._undo_stack: list[bulk.BulkOutcome] = []
        self.group_notes: dict[str, str] = {}
        self.thumbnail_loader = ThumbnailLoader(parent=self)

        self._build_ui()
        self._install_shortcuts()
        self._update_actions()

    # --- construction ---------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(8, 8, 8, 8)

        outer.addLayout(self._build_toolbar())

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_left_panel())
        splitter.addWidget(self._build_center_panel())
        splitter.addWidget(self._build_right_panel())
        splitter.setSizes([280, 760, 300])
        outer.addWidget(splitter, stretch=1)

        outer.addLayout(self._build_bottom_bar())

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("Select a folder to begin.")

    def _build_toolbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()

        self.select_button = QPushButton("Select Folder…")
        self.select_button.clicked.connect(self.choose_folder)
        bar.addWidget(self.select_button)

        self.folder_label = QLabel("No folder selected")
        self.folder_label.setStyleSheet("color: #999;")
        bar.addWidget(self.folder_label, stretch=1)

        self.scan_button = QPushButton("Scan")
        self.scan_button.clicked.connect(self.start_scan)
        bar.addWidget(self.scan_button)

        self.cancel_button = QPushButton("Cancel Scan")
        self.cancel_button.clicked.connect(self.cancel_scan)
        self.cancel_button.setVisible(False)
        bar.addWidget(self.cancel_button)

        return bar

    def _build_left_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        layout.addWidget(QLabel("<b>Duplicate groups</b>"))

        self.filter_combo = QComboBox()
        for label, _ in FILTERS:
            self.filter_combo.addItem(label)
        self.filter_combo.currentIndexChanged.connect(self.apply_filters)
        layout.addWidget(self.filter_combo)

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search file or folder name…")
        self.search_box.textChanged.connect(self.apply_filters)
        layout.addWidget(self.search_box)

        self.undecided_only = QComboBox()
        self.undecided_only.addItems(["Show all", "Only undecided groups", "Only decided groups"])
        self.undecided_only.currentIndexChanged.connect(self.apply_filters)
        layout.addWidget(self.undecided_only)

        self.location_combo = QComboBox()
        for label, _ in LOCATION_FILTERS:
            self.location_combo.addItem(label)
        self.location_combo.setToolTip(
            "Groups whose files all sit in one folder are usually quick calls; "
            "groups spanning folders need more thought."
        )
        self.location_combo.currentIndexChanged.connect(self.apply_filters)
        layout.addWidget(self.location_combo)

        self.confidence_combo = QComboBox()
        for label, _, _ in CONFIDENCE_FILTERS:
            self.confidence_combo.addItem(label)
        self.confidence_combo.setToolTip(
            "How sure the tool is that a group's files are the same picture. "
            "Exact (SHA-256) matches are always 1.00; similar-image groups score "
            "lower the further apart their hashes are."
        )
        self.confidence_combo.currentIndexChanged.connect(self.apply_filters)
        layout.addWidget(self.confidence_combo)

        self.sort_combo = QComboBox()
        for label, _ in SORTS:
            self.sort_combo.addItem(label)
        self.sort_combo.currentIndexChanged.connect(self.apply_filters)
        layout.addWidget(self.sort_combo)

        self.group_list = QListWidget()
        self.group_list.currentRowChanged.connect(self._on_group_selected)
        layout.addWidget(self.group_list, stretch=1)

        return panel

    def _build_center_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        self.group_header = QLabel("No group selected")
        self.group_header.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(self.group_header)

        self.group_subheader = QLabel(
            "Every file starts undecided. Mark each one Keep or Delete."
        )
        self.group_subheader.setStyleSheet("color: #999;")
        layout.addWidget(self.group_subheader)

        self.position_label = QLabel("")
        self.position_label.setStyleSheet("color: #7fa87f; font-size: 12px;")
        layout.addWidget(self.position_label)

        self.viewer = GroupViewer(self.config, loader=self.thumbnail_loader)
        self.viewer.decision_changed.connect(self._on_decision_changed)
        self.viewer.navigate.connect(self._on_navigate)
        self.viewer.bulk_applied.connect(self._on_bulk_applied)
        layout.addWidget(self.viewer, stretch=1)

        actions = QHBoxLayout()
        self.recommend_button = QPushButton("Keep ★ recommended, delete rest")
        self.recommend_button.setToolTip(
            "Applies to this group only. Nothing is deleted until you confirm "
            "on the final screen."
        )
        self.recommend_button.clicked.connect(self.apply_recommendation)
        self.delete_group_button = QPushButton("Delete whole group…")
        self.delete_group_button.setToolTip(
            "Marks every file in this group for deletion, keeping none. "
            "Nothing is deleted until you confirm on the final screen."
        )
        self.delete_group_button.clicked.connect(self.delete_whole_group)
        self.compare_button = QPushButton("Compare side by side")
        self.compare_button.clicked.connect(self.open_compare)
        self.undo_button = QPushButton("Undo")
        self.undo_button.clicked.connect(self.undo_last)
        actions.addWidget(self.recommend_button)
        actions.addWidget(self.delete_group_button)
        actions.addWidget(self.compare_button)
        actions.addWidget(self.undo_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        nav = QHBoxLayout()
        self.prev_button = QPushButton("← Previous Group")
        self.prev_button.clicked.connect(self.previous_group)
        self.skip_button = QPushButton("Skip Group")
        self.skip_button.clicked.connect(self.skip_group)
        self.next_button = QPushButton("Next Group →")
        self.next_button.clicked.connect(self.next_group)
        self.next_undecided_button = QPushButton("Next undecided")
        self.next_undecided_button.clicked.connect(self.next_undecided)
        nav.addWidget(self.prev_button)
        nav.addWidget(self.skip_button)
        nav.addStretch(1)
        nav.addWidget(self.next_undecided_button)
        nav.addWidget(self.next_button)
        layout.addLayout(nav)

        return panel

    def _build_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        layout.addWidget(QLabel("<b>Progress</b>"))
        self.stats_label = QLabel("No scan yet.")
        self.stats_label.setWordWrap(True)
        layout.addWidget(self.stats_label)

        layout.addWidget(QLabel("<b>Notes for this group</b>"))
        self.notes_box = QTextEdit()
        self.notes_box.setPlaceholderText(
            "Anything worth remembering about this group — saved with your review."
        )
        self.notes_box.setMaximumHeight(110)
        self.notes_box.textChanged.connect(self._on_notes_changed)
        layout.addWidget(self.notes_box)

        layout.addWidget(QLabel("<b>Shortcuts</b>"))
        self.shortcut_label = QLabel()
        self.shortcut_label.setWordWrap(True)
        self.shortcut_label.setStyleSheet("color: #bbb; font-size: 12px;")
        layout.addWidget(self.shortcut_label)
        self._refresh_shortcut_help()

        layout.addStretch(1)

        safety = QLabel(
            "This app never deletes on its own. Files you mark for deletion are "
            "moved to the Recycle Bin only after you confirm on the final screen."
        )
        safety.setWordWrap(True)
        safety.setStyleSheet("color: #7fa87f; font-size: 12px;")
        layout.addWidget(safety)

        return panel

    def _build_bottom_bar(self) -> QHBoxLayout:
        bar = QHBoxLayout()

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        bar.addWidget(self.progress_bar, stretch=1)

        self.bulk_button = QPushButton("Apply ★ to all undecided…")
        self.bulk_button.setToolTip(
            "Keeps the recommended file in every group you have not touched yet. "
            "Shows exactly what it will do before applying."
        )
        self.bulk_button.clicked.connect(self.apply_recommendation_to_all)
        bar.addWidget(self.bulk_button)

        self.settings_button = QPushButton("Input Settings…")
        self.settings_button.clicked.connect(self.open_input_settings)
        bar.addWidget(self.settings_button)

        self.summary_button = QPushButton("Review Summary")
        self.summary_button.clicked.connect(self.open_review_summary)
        bar.addWidget(self.summary_button)

        return bar

    # --- shortcuts ------------------------------------------------------

    @staticmethod
    def _shortcut_blocked() -> bool:
        """True when a text field has focus.

        Single-key shortcuts are processed before the focus widget sees the
        key, so without this, typing "d" into the search box would mark a file
        for deletion.
        """
        from PySide6.QtWidgets import QApplication, QLineEdit, QTextEdit

        focused = QApplication.focusWidget()
        return isinstance(focused, (QLineEdit, QTextEdit))

    def _install_shortcuts(self) -> None:
        self._shortcuts: list[QShortcut] = []
        handlers = {
            "keep": lambda: self.viewer.apply_to_focused(Decision.KEEP),
            "delete": lambda: self.viewer.apply_to_focused(Decision.DELETE),
            "next_group": self.next_group,
            "prev_group": self.previous_group,
            "skip_group": self.skip_group,
            "apply_recommendation": self.apply_recommendation,
            "next_undecided": self.next_undecided,
            "compare": self.open_compare,
            "undo": self.undo_last,
        }
        for action, handler in handlers.items():
            sequence = self.config.key_for(action)
            if not sequence:
                continue
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self._guarded(handler))
            self._shortcuts.append(shortcut)

        # Up/Down move the keyboard cursor within the group. Fixed rather than
        # rebindable: they are navigation, and every list in the OS uses them.
        for sequence, handler in (
            ("Up", self.viewer.focus_previous),
            ("Down", self.viewer.focus_next),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self._guarded(handler))
            self._shortcuts.append(shortcut)

        # 1-9 keep that numbered file and mark the group's others for deletion.
        for number in input_config.KEEP_NTH_KEYS:
            shortcut = QShortcut(QKeySequence(number), self)
            shortcut.activated.connect(self._guarded(self._make_keep_nth(int(number))))
            self._shortcuts.append(shortcut)

    def _guarded(self, handler):
        """Wrap a shortcut handler so it does nothing while typing."""
        def run() -> None:
            if self._shortcut_blocked():
                return
            handler()
        return run

    def _make_keep_nth(self, position: int):
        def run() -> None:
            if not self.viewer.keep_nth(position):
                return
            self.statusBar().showMessage(
                f"Kept file {position}, marked the rest of the group for deletion."
            )
        return run

    def _rebuild_shortcuts(self) -> None:
        for shortcut in getattr(self, "_shortcuts", []):
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._install_shortcuts()
        self._refresh_shortcut_help()

    def _refresh_shortcut_help(self) -> None:
        from .input_config import ACTION_LABELS, ACTIONS, GESTURE_LABELS

        lines = [
            f"{ACTION_LABELS[a]}: <b>{self.config.key_for(a)}</b>"
            + (
                f" / {GESTURE_LABELS[self.config.gesture_for(a)]}"
                if self.config.gesture_for(a) != "none" else ""
            )
            for a in ACTIONS
        ]
        lines.append("Move between files: <b>↑</b> / <b>↓</b>")
        lines.append("Keep file N, delete rest: <b>1</b>–<b>9</b>")
        lines.append(
            f"Auto-advance: <b>{'on' if self.config.auto_advance else 'off'}</b>"
        )
        threads = self.config.scan_workers or default_workers()
        suffix = "" if self.config.scan_workers else " (auto)"
        lines.append(f"Hashing threads: <b>{threads}</b>{suffix}")
        self.shortcut_label.setText("<br>".join(lines))

    # --- scanning -------------------------------------------------------

    def choose_folder(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select folder to scan")
        if not directory:
            return
        self.selected_folder = Path(directory)
        self.folder_label.setText(str(self.selected_folder))
        self.statusBar().showMessage(f"Ready to scan {self.selected_folder}")
        self._update_actions()

    def start_scan(self) -> None:
        if self.selected_folder is None:
            QMessageBox.information(self, "No folder", "Select a folder to scan first.")
            return
        if self.worker is not None and self.worker.isRunning():
            return

        self.groups = []
        self.visible_groups = []
        self.group_list.clear()
        self.viewer.show_group(None)
        self.current_index = -1

        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self.cancel_button.setVisible(True)
        self.scan_button.setEnabled(False)
        self.select_button.setEnabled(False)

        # Parented to the window so Qt owns the thread object: dropping the last
        # Python reference while run() is still on the stack would destroy a
        # running QThread and abort the process.
        self.scan_root = self.selected_folder
        self._undo_stack.clear()
        self.group_notes = {}
        self.worker = ScanWorker(
            self.selected_folder, workers=self.config.workers_or_none(), parent=self
        )
        self.worker.setObjectName("ScanWorker")
        self.worker.progress.connect(self._on_progress)
        self.worker.finished_scan.connect(self._on_scan_finished)
        self.worker.failed.connect(self._on_scan_failed)
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.start()

    def cancel_scan(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel()
            self.statusBar().showMessage("Cancelling scan…")

    def _on_progress(self, phase: str, current: int, total: int) -> None:
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(current)
            self.statusBar().showMessage(f"{phase}: {current} / {total}")
        else:
            self.progress_bar.setRange(0, 0)
            self.statusBar().showMessage(
                f"{phase}…" if current == 0 else f"{phase}: {current} files"
            )

    def _on_scan_failed(self, message: str) -> None:
        self._reset_scan_ui()
        QMessageBox.critical(self, "Scan failed", message)
        self.statusBar().showMessage("Scan failed.")

    def _on_scan_finished(self, result: ScanResult) -> None:
        self._reset_scan_ui()
        self.scan_result = result
        self.groups = result.groups
        self.apply_filters()

        try:
            report_path = report_module.write_report(result)
            report_note = f" Report: {report_path}"
        except OSError as exc:
            report_note = f" (report not written: {exc})"

        state = "cancelled" if result.cancelled else "complete"
        self.statusBar().showMessage(
            f"Scan {state}: {result.scanned_files} files, {len(result.groups)} groups."
            + report_note
        )
        self._offer_session_restore()
        self._refresh_stats()
        if self.visible_groups:
            self.group_list.setCurrentRow(0)

    def _offer_session_restore(self) -> None:
        """Offer to re-apply decisions from an interrupted review of this folder."""
        if self.scan_root is None or not self.groups:
            return
        try:
            data = session_module.load(self.scan_root)
        except OSError:
            return
        if not data:
            return

        answer = QMessageBox.question(
            self, "Resume previous review",
            f"An unfinished review of this folder was found "
            f"({session_module.describe(data)}).<br><br>"
            f"Restore those decisions? Files that changed since then are left "
            f"undecided, and nothing is deleted either way.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            session_module.clear(self.scan_root)
            return

        outcome = session_module.apply_to_groups(self.groups, data)
        self.group_notes = session_module.notes_from(data)
        self.apply_filters()
        self._refresh_stats()

        note = f"Restored {outcome.restored} decision(s)."
        if outcome.skipped_changed:
            note += f" {outcome.skipped_changed} file(s) changed and stayed undecided."
        if outcome.skipped_missing:
            note += f" {outcome.skipped_missing} file(s) are no longer present."
        self.statusBar().showMessage(note)

    def _reset_scan_ui(self) -> None:
        """Restore the toolbar.  Deliberately does not drop ``self.worker`` --
        this runs inside a signal emitted from the worker thread's own run(),
        so the thread object must outlive it (see ``_on_worker_finished``)."""
        self.progress_bar.setVisible(False)
        self.cancel_button.setVisible(False)
        self.scan_button.setEnabled(True)
        self.select_button.setEnabled(True)
        self._update_actions()

    def _on_worker_finished(self) -> None:
        """QThread.finished: run() has returned, so the thread is safe to drop."""
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.deleteLater()
        self._update_actions()

    # --- list, filters, navigation --------------------------------------

    @staticmethod
    def _spans_folders(group: DuplicateGroup) -> bool:
        return len({f.path.parent for f in group.files}) > 1

    def apply_filters(self) -> None:
        kind = FILTERS[self.filter_combo.currentIndex()][1]
        query = self.search_box.text().strip().lower()
        mode = self.undecided_only.currentIndex()
        location = LOCATION_FILTERS[self.location_combo.currentIndex()][1]
        _, low, high = CONFIDENCE_FILTERS[self.confidence_combo.currentIndex()]

        def in_confidence_band(group: DuplicateGroup) -> bool:
            if group.confidence < low:
                return False
            # The top band has to include 1.00 itself, which every exact match
            # scores; every other band stops short of the one above it.
            return group.confidence <= high if high >= 1.0 else group.confidence < high

        def matches(group: DuplicateGroup) -> bool:
            if kind is not None and group.match_kind is not kind:
                return False
            if query and not any(query in str(f.path).lower() for f in group.files):
                return False
            if mode == 1 and group.is_fully_decided:
                return False
            if mode == 2 and not group.is_fully_decided:
                return False
            if location == "same" and self._spans_folders(group):
                return False
            if location == "spanning" and not self._spans_folders(group):
                return False
            if not in_confidence_band(group):
                return False
            return True

        visible = [g for g in self.groups if matches(g)]

        sort_key = SORTS[self.sort_combo.currentIndex()][1]
        if sort_key == "waste":
            visible.sort(key=lambda g: -sum(f.size for f in g.files))
        elif sort_key == "count":
            visible.sort(key=lambda g: -len(g))
        elif sort_key == "confidence":
            visible.sort(key=lambda g: g.confidence)
        elif sort_key == "confidence_desc":
            visible.sort(key=lambda g: -g.confidence)
        else:
            visible.sort(key=lambda g: str(g.files[0].path))

        self.visible_groups = visible
        self._repopulate_list()

    def _repopulate_list(self) -> None:
        self.group_list.blockSignals(True)
        self.group_list.clear()
        for group in self.visible_groups:
            item = QListWidgetItem(self._list_label(group))
            item.setToolTip(
                f"{group.match_kind.value} match, confidence {group.confidence:.2f}"
            )
            self.group_list.addItem(item)
        self.group_list.blockSignals(False)

        if self.visible_groups:
            row = min(max(self.current_index, 0), len(self.visible_groups) - 1)
            self.group_list.setCurrentRow(row)
        else:
            self.current_index = -1
            self.viewer.show_group(None)
            self.group_header.setText("No groups match the current filters")
            self.group_subheader.setText("")
        self._update_actions()

    def _on_notes_changed(self) -> None:
        group = self.viewer.group
        if group is None:
            return
        self.group_notes[session_module.group_key(group)] = self.notes_box.toPlainText()
        self._save_session()

    def _load_notes_for(self, group: DuplicateGroup) -> None:
        self.notes_box.blockSignals(True)
        self.notes_box.setPlainText(self.group_notes.get(session_module.group_key(group), ""))
        self.notes_box.blockSignals(False)

    def _on_group_selected(self, row: int) -> None:
        if row < 0 or row >= len(self.visible_groups):
            return
        self.current_index = row
        group = self.visible_groups[row]
        self.viewer.show_group(group)
        self._load_notes_for(group)

        self.group_header.setText(
            f"Group {group.group_id} — {len(group)} files "
            f"({group.match_kind.value}, confidence {group.confidence:.2f})"
        )
        self.group_subheader.setText(
            "Every file starts undecided. The ★ badge is a suggestion only — "
            "you decide what to keep."
        )
        self._refresh_position()
        self._update_actions()

    def next_group(self) -> None:
        if self.current_index < len(self.visible_groups) - 1:
            self.group_list.setCurrentRow(self.current_index + 1)
        else:
            self.statusBar().showMessage("This is the last group.")

    def previous_group(self) -> None:
        if self.current_index > 0:
            self.group_list.setCurrentRow(self.current_index - 1)
        else:
            self.statusBar().showMessage("This is the first group.")

    def skip_group(self) -> None:
        """Leave every decision in this group untouched and move on."""
        self.next_group()

    def _on_navigate(self, action: str) -> None:
        {"next_group": self.next_group,
         "prev_group": self.previous_group,
         "skip_group": self.skip_group}[action]()

    def _record_undo(self, outcome) -> None:
        if outcome is None or outcome.is_empty:
            return
        self._undo_stack.append(outcome)
        del self._undo_stack[:-UNDO_DEPTH]

    def _on_bulk_applied(self, outcome) -> None:
        self._record_undo(outcome)
        self._after_decisions_changed()

    def undo_last(self) -> None:
        """Revert the most recent decision or bulk action."""
        if not self._undo_stack:
            self.statusBar().showMessage("Nothing to undo.")
            return
        outcome = self._undo_stack.pop()
        bulk.undo(outcome)
        self.viewer.refresh()
        self._after_decisions_changed()
        self.statusBar().showMessage(
            f"Undid {len(outcome.changes)} decision(s)."
        )

    def apply_recommendation(self) -> None:
        """Keep the ★ file in the current group, mark the rest for deletion."""
        if self.viewer.group is None:
            return
        if not self.viewer.apply_recommendation():
            self.statusBar().showMessage("This group has no recommendation.")
            return
        self.statusBar().showMessage(
            "Kept the recommended file — nothing is deleted until you confirm."
        )

    def delete_whole_group(self) -> None:
        """Mark every file in the current group for deletion, keeping none.

        Asked for confirmation here rather than only on the final screen: every
        other action in the app leaves a copy behind, so this one should not be
        one click away from a mis-aimed cursor.
        """
        group = self.viewer.group
        if group is None or not group.members:
            return

        total_bytes = sum(m.file.size for m in group.members)
        answer = QMessageBox.question(
            self, "Delete every file in this group?",
            f"This marks all <b>{len(group.members)}</b> file(s) in group "
            f"{group.group_id} for deletion — <b>{human_bytes(total_bytes)}</b> — "
            f"keeping <b>no copy at all</b>.<br><br>"
            f"Use this only when the whole group is junk. "
            f"<b>Nothing is deleted</b> until you confirm on the final screen, "
            f"and this can be undone.",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
        )
        if answer != QMessageBox.Yes:
            return

        if not self.viewer.delete_group():
            return
        self.statusBar().showMessage(
            f"Marked all {len(group.members)} file(s) in this group for deletion. "
            f"Undo is available."
        )

    def apply_recommendation_to_all(self) -> None:
        """Bulk-apply the recommendation to every untouched group."""
        if not self.groups:
            return

        group_count, file_count, total_bytes = bulk.preview_recommendation_to_all(self.groups)
        if not group_count:
            QMessageBox.information(
                self, "Nothing to apply",
                "Every group has either been reviewed already or has no recommendation.",
            )
            return

        answer = QMessageBox.question(
            self, "Apply recommendation to all undecided groups",
            f"This will mark <b>{file_count}</b> file(s) across <b>{group_count}</b> "
            f"group(s) for deletion, keeping the ★ recommended file in each — "
            f"<b>{human_bytes(total_bytes)}</b>.<br><br>"
            f"Groups you have already reviewed are left untouched. "
            f"<b>Nothing is deleted</b> until you confirm on the final screen, "
            f"and this can be undone.",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
        )
        if answer != QMessageBox.Yes:
            return

        outcome = bulk.apply_recommendation_to_all(self.groups)
        self._record_undo(outcome)
        self.viewer.refresh()
        self._after_decisions_changed()
        self.statusBar().showMessage(
            f"Marked {outcome.marked_for_deletion} file(s) across "
            f"{outcome.groups_touched} group(s). Undo is available."
        )

    def open_compare(self) -> None:
        """Full-size side-by-side view of the current group."""
        group = self.viewer.group
        if group is None:
            return
        dialog = CompareDialog(group, self)
        dialog.decisions_changed.connect(self.viewer.refresh)
        dialog.decisions_changed.connect(self._after_decisions_changed)
        dialog.exec()
        self.viewer.refresh()
        self._after_decisions_changed()

    def next_undecided(self) -> None:
        """Jump to the next group that still needs a decision."""
        if not self.visible_groups:
            return
        total = len(self.visible_groups)
        for offset in range(1, total + 1):
            index = (self.current_index + offset) % total
            if not self.visible_groups[index].is_fully_decided:
                self.group_list.setCurrentRow(index)
                return
        self.statusBar().showMessage("Every visible group has been decided.")

    def _after_decisions_changed(self) -> None:
        """Shared tail for anything that alters decisions."""
        self._refresh_stats()
        self._refresh_position()
        self._refresh_current_list_item()
        self._save_session()
        self._update_actions()

    def _refresh_current_list_item(self) -> None:
        if not (0 <= self.current_index < len(self.visible_groups)):
            return
        group = self.visible_groups[self.current_index]
        item = self.group_list.item(self.current_index)
        if item is not None:
            item.setText(self._list_label(group))

    def _list_label(self, group: DuplicateGroup) -> str:
        size = sum(f.size for f in group.files)
        mark = "✓" if group.is_fully_decided else "•"
        # Confidence on the row, not just in the tooltip: sorting or filtering by
        # it is hard to trust when the number it orders by is invisible.
        return (
            f"{mark} Group {group.group_id} — {len(group)} files, "
            f"{human_bytes(size)} · {group.confidence:.2f}"
        )

    def _refresh_position(self) -> None:
        if not self.visible_groups or self.current_index < 0:
            self.position_label.setText("")
            return
        decided = sum(1 for g in self.groups if g.is_fully_decided)
        total = len(self.groups)
        percent = (decided / total * 100) if total else 0
        reclaim = sum(g.reclaimable_bytes for g in self.groups)
        self.position_label.setText(
            f"Group {self.current_index + 1} of {len(self.visible_groups)} shown · "
            f"{decided}/{total} groups reviewed ({percent:.0f}%) · "
            f"{human_bytes(reclaim)} marked so far"
        )

    def _save_session(self) -> None:
        """Persist decisions so a long review survives closing the app."""
        if self.scan_root is None or not self.groups:
            return
        try:
            session_module.save(self.scan_root, self.groups, notes=self.group_notes)
        except OSError:
            pass  # A session we cannot write is not worth interrupting review.

    def _on_decision_changed(self, member, decision, previous=None) -> None:
        # Record for undo. The card has already applied the change, so the
        # previous value is reconstructed from what it cannot now be.
        if previous is not None:
            self._record_undo(
                bulk.BulkOutcome(
                    changes=[bulk.DecisionChange(member, previous, decision)],
                    groups_touched=1,
                )
            )
        self._after_decisions_changed()
        if 0 <= self.current_index < len(self.visible_groups):
            group = self.visible_groups[self.current_index]
            if self.config.auto_advance and group.is_fully_decided:
                self.next_group()

    # --- summary and deletion -------------------------------------------

    def _refresh_stats(self) -> None:
        if not self.groups:
            self.stats_label.setText("No scan yet.")
            return
        kept = sum(len(g.decisions(Decision.KEEP)) for g in self.groups)
        marked = sum(len(g.decisions(Decision.DELETE)) for g in self.groups)
        undecided = sum(len(g.decisions(Decision.UNDECIDED)) for g in self.groups)
        reclaim = sum(g.reclaimable_bytes for g in self.groups)
        decided_groups = sum(1 for g in self.groups if g.is_fully_decided)
        self.stats_label.setText(
            f"Groups: {len(self.groups)} ({decided_groups} fully decided)<br>"
            f"Keep: {kept}<br>Delete: {marked}<br>Undecided: {undecided}<br>"
            f"Reclaimable: <b>{human_bytes(reclaim)}</b>"
        )

    def _update_actions(self) -> None:
        has_groups = bool(self.visible_groups)
        self.prev_button.setEnabled(has_groups and self.current_index > 0)
        self.next_button.setEnabled(
            has_groups and self.current_index < len(self.visible_groups) - 1
        )
        self.skip_button.setEnabled(has_groups)
        self.summary_button.setEnabled(
            any(g.decisions(Decision.DELETE) for g in self.groups)
        )
        current = self.viewer.group
        self.recommend_button.setEnabled(current is not None and current.recommended_keep is not None)
        self.delete_group_button.setEnabled(current is not None and bool(current.members))
        self.compare_button.setEnabled(current is not None)
        self.undo_button.setEnabled(bool(self._undo_stack))
        self.bulk_button.setEnabled(bool(self.groups))
        self.next_undecided_button.setEnabled(
            any(not g.is_fully_decided for g in self.visible_groups)
        )
        self.scan_button.setEnabled(
            self.selected_folder is not None
            and (self.worker is None or not self.worker.isRunning())
        )

    def open_input_settings(self) -> None:
        dialog = InputSettingsDialog(self.config, self)
        if dialog.exec() != InputSettingsDialog.Accepted:
            return
        self.config = dialog.config
        input_config.save(self.config)
        self.viewer.config = self.config
        self._rebuild_shortcuts()
        # Rebuild the cards so their button captions show the new shortcuts.
        if 0 <= self.current_index < len(self.visible_groups):
            self.viewer.show_group(self.visible_groups[self.current_index])
        self.statusBar().showMessage("Input settings saved.")

    def open_review_summary(self) -> None:
        if not self.groups:
            return

        summary = ReviewSummaryDialog(self.groups, self)
        if summary.exec() != ReviewSummaryDialog.Accepted:
            if summary.wants_edit:
                self.statusBar().showMessage("Back to review — nothing was deleted.")
            return

        try:
            # Groups where *every* file is marked are allowed through, but only
            # after the extra confirmation below -- a group with an undecided
            # member still fails validation here.
            plan = build_plan(self.groups, allow_empty_groups=True)
        except DeletionRefused as exc:
            QMessageBox.critical(
                self, "Cannot delete",
                f"{exc}\n\nNothing has been deleted. Mark at least one file as Keep "
                f"in every affected group — or mark every file in the group for "
                f"deletion if you want no copy kept.",
            )
            return

        if plan.is_empty:
            QMessageBox.information(self, "Nothing marked", "No files are marked for deletion.")
            return

        if plan.emptied_groups and not self._confirm_emptied_groups(plan):
            self.statusBar().showMessage("Deletion cancelled — nothing was deleted.")
            return

        confirmation = FinalConfirmationDialog(plan, self)
        confirmation.exec()
        if not confirmation.confirmed:
            self.statusBar().showMessage("Deletion cancelled — nothing was deleted.")
            return

        self._start_deletion(plan)

    def _confirm_emptied_groups(self, plan) -> bool:
        """Confirm the groups that will lose every copy, by name.

        The final screen reports a file count and a size; that is the wrong
        place to learn that some group is about to vanish completely.  Listing
        the group numbers makes an accidental "delete all" visible while it is
        still reversible.
        """
        ids = ", ".join(str(gid) for gid in plan.emptied_groups[:20])
        if len(plan.emptied_groups) > 20:
            ids += f", … (+{len(plan.emptied_groups) - 20} more)"
        answer = QMessageBox.warning(
            self, "Some groups will keep no copy",
            f"<b>{len(plan.emptied_groups)}</b> group(s) have every file marked "
            f"for deletion, so <b>no copy of those files will remain</b>.<br><br>"
            f"Group(s): {ids}<br><br>"
            f"They go to the Recycle Bin, not straight to permanent deletion. "
            f"Continue?",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
        )
        return answer == QMessageBox.Yes

    def _start_deletion(self, plan) -> None:
        """Run the trash operation on a worker so the window stays responsive.

        Thousands of files take long enough that doing this inline would freeze
        the UI -- which looks like a crash at the exact moment the user is most
        anxious about what the app is doing to their photos.
        """
        dialog = QProgressDialog(
            "Moving files to the Recycle Bin…", "Stop", 0, plan.file_count, self
        )
        dialog.setWindowTitle("Deleting")
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setValue(0)

        # Parented so Qt owns the thread; see the scan worker for the same
        # reason (a garbage-collected running QThread aborts the process).
        worker = DeletionWorker(plan, parent=self)
        self.deletion_worker = worker

        def on_progress(done: int, total: int, path: str) -> None:
            dialog.setValue(done)
            dialog.setLabelText(f"Moving to Recycle Bin ({done} of {total})…\n{path}")

        worker.progress.connect(on_progress)
        dialog.canceled.connect(worker.cancel)
        worker.finished_deletion.connect(lambda outcome: self._on_deletion_finished(outcome, dialog))
        worker.failed.connect(lambda message: self._on_deletion_failed(message, dialog))
        worker.finished.connect(self._on_deletion_worker_finished)
        worker.start()

    def _on_deletion_worker_finished(self) -> None:
        worker, self.deletion_worker = self.deletion_worker, None
        if worker is not None:
            worker.deleteLater()

    def _on_deletion_failed(self, message: str, dialog) -> None:
        dialog.close()
        QMessageBox.critical(self, "Deletion failed", message)
        self.statusBar().showMessage("Deletion failed.")

    def _on_deletion_finished(self, outcome, dialog) -> None:
        dialog.close()

        try:
            log_path = report_module.append_deletion_log(
                outcome.deleted,
                bytes_freed=outcome.bytes_freed,
                failed=outcome.failed,
            )
        except OSError as exc:
            log_path = f"(log not written: {exc})"

        DeletionResultDialog(outcome, log_path, self).exec()
        self._undo_stack.clear()   # those decisions have been acted on
        if self.scan_root is not None:
            session_module.clear(self.scan_root)
        self._drop_deleted(outcome.deleted)

        message = f"Moved {outcome.success_count} file(s) to the Recycle Bin."
        if outcome.cancelled:
            message += " Stopped early — the rest were left alone."
        self.statusBar().showMessage(message)

    def _drop_deleted(self, deleted: list[Path]) -> None:
        """Remove trashed files from the in-memory groups after a deletion."""
        gone = set(deleted)
        for group in self.groups:
            group.members = [m for m in group.members if m.path not in gone]
        self.groups = [g for g in self.groups if len(g) > 1]
        self.apply_filters()
        self._refresh_stats()

    def closeEvent(self, event) -> None:
        """Never let the process exit with the scan thread still running."""
        self._save_session()
        self.thumbnail_loader.cancel_all()
        self.thumbnail_loader.wait(2000)
        try:
            from .thumbnails import prune_cache

            prune_cache()
        except Exception:
            pass  # Tidying the cache must never block shutdown.
        for worker in (self.worker, self.deletion_worker):
            if worker is not None and worker.isRunning():
                worker.cancel()
                if not worker.wait(5000):
                    worker.terminate()
                    worker.wait(1000)
        super().closeEvent(event)
