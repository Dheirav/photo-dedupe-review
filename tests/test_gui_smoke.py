"""Headless checks that the Qt layer is wired to the core safety rules.

These run under the ``offscreen`` platform plugin, so no display is needed.
They are skipped entirely when PySide6 is not installed.
"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from core.deletion import DeletionPlan  # noqa: E402
from core.models import Decision  # noqa: E402
from gui.dialogs import FinalConfirmationDialog, ReviewSummaryDialog  # noqa: E402
from gui.group_viewer import GroupViewer  # noqa: E402
from gui.input_config import InputConfig  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_main_window_constructs(qapp):
    from gui.main_window import MainWindow

    window = MainWindow()
    assert window.groups == []
    assert window.current_index == -1
    window.close()


def test_viewer_renders_every_file_undecided(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    viewer.show_group(group)

    assert len(viewer.cards) == 3
    for card in viewer.cards:
        assert not card.keep_button.isChecked()
        assert not card.delete_button.isChecked()
        assert card.member.decision is Decision.UNDECIDED


def test_clicking_keep_updates_the_model(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg"])
    viewer.show_group(group)

    viewer.cards[0].keep_button.click()

    assert group.members[0].decision is Decision.KEEP
    assert group.members[1].decision is Decision.UNDECIDED
    assert group.has_keeper


def test_clicking_the_same_choice_twice_returns_to_undecided(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg"])
    viewer.show_group(group)

    viewer.cards[1].delete_button.click()
    assert group.members[1].decision is Decision.DELETE

    viewer.cards[1].delete_button.click()
    assert group.members[1].decision is Decision.UNDECIDED


def test_keyboard_decision_advances_focus(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg"])
    viewer.show_group(group)

    viewer.apply_to_focused(Decision.KEEP)
    assert group.members[0].decision is Decision.KEEP
    assert viewer.focused_card is viewer.cards[1]


def test_final_confirmation_is_not_confirmed_until_acknowledged(qapp, tmp_path):
    plan = DeletionPlan(paths=[tmp_path / "a.jpg"], total_bytes=10, group_count=1)
    dialog = FinalConfirmationDialog(plan)

    assert not dialog.proceed_button.isEnabled(), "Proceed starts disabled"
    assert not dialog.confirmed

    dialog.acknowledge.setChecked(True)
    assert dialog.proceed_button.isEnabled()

    # Still not confirmed until the dialog is actually accepted.
    assert not dialog.confirmed
    dialog.accept()
    assert dialog.confirmed


def test_cancelling_final_confirmation_is_not_confirmed(qapp, tmp_path):
    plan = DeletionPlan(paths=[tmp_path / "a.jpg"], total_bytes=10, group_count=1)
    dialog = FinalConfirmationDialog(plan)
    dialog.acknowledge.setChecked(True)
    dialog.reject()

    assert not dialog.confirmed


def test_scan_worker_runs_and_is_released_cleanly(
    qapp, tmp_path, image_factory, monkeypatch
):
    """Regression: the worker used to be dropped while run() was still on the
    stack, destroying a running QThread and aborting the process."""
    import shutil
    import time

    import core.cache as cache_module
    import core.report as report_module
    import core.session as session_module
    import gui.thumbnails as thumbnails_module
    from gui.main_window import MainWindow

    # Never touch the user's real cache, sessions, reports or thumbnails.
    monkeypatch.setattr(cache_module, "DEFAULT_CACHE_PATH", tmp_path / "cache.sqlite3")
    monkeypatch.setattr(session_module, "SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(report_module, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(thumbnails_module, "THUMBNAIL_CACHE_DIR", tmp_path / "thumbs")

    # A scan failure pops a modal QMessageBox, which would block forever in a
    # headless run -- surface it as a test failure instead.
    failures: list[str] = []
    monkeypatch.setattr(
        MainWindow, "_on_scan_failed",
        lambda self, message: failures.append(message),
    )

    original = image_factory("photos/a.png", color=(90, 140, 60))
    shutil.copy(original, original.parent / "b.png")

    window = MainWindow()
    window.selected_folder = original.parent
    window.start_scan()
    assert window.worker is not None

    deadline = time.monotonic() + 30
    while window.worker is not None and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert not failures, f"the scan failed: {failures}"
    assert window.worker is None, "the worker must be released once run() returns"
    assert len(window.groups) == 1
    assert all(m.decision is Decision.UNDECIDED for m in window.groups[0].members)
    window.close()


def _find_button(dialog, prefix: str):
    from PySide6.QtWidgets import QDialogButtonBox

    for box in dialog.findChildren(QDialogButtonBox):
        for button in box.buttons():
            if button.text().startswith(prefix):
                return button
    return None


def test_review_summary_blocks_continue_with_nothing_marked(qapp, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    dialog = ReviewSummaryDialog([group])

    button = _find_button(dialog, "Continue")
    assert button is not None and not button.isEnabled()


def test_review_summary_allows_continue_once_something_is_marked(qapp, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE
    dialog = ReviewSummaryDialog([group])

    button = _find_button(dialog, "Continue")
    assert button is not None and button.isEnabled()


def test_input_settings_rejects_conflicting_bindings(qapp, monkeypatch):
    from PySide6.QtGui import QKeySequence
    from PySide6.QtWidgets import QMessageBox

    from gui.dialogs import InputSettingsDialog

    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning",
        staticmethod(lambda *args, **kwargs: warnings.append(args[2])),
    )

    dialog = InputSettingsDialog(InputConfig())
    # Bind Delete to the same key as Keep.
    dialog._key_edits["delete"].setKeySequence(QKeySequence("K"))

    assert dialog.result_config().conflicts()
    dialog._on_accept()

    assert warnings, "the user must be told about the conflict"
    assert dialog.result() != QDialog.Accepted, "a conflicting binding must not save"


def test_settings_dialog_round_trips_the_worker_count(qapp):
    from gui.dialogs import InputSettingsDialog

    dialog = InputSettingsDialog(InputConfig(scan_workers=5))
    assert dialog.scan_workers.value() == 5

    dialog.scan_workers.setValue(9)
    assert dialog.result_config().scan_workers == 9

    dialog._restore_defaults()
    assert dialog.result_config().scan_workers == 0


# --- new review-throughput features -------------------------------------

def _window(tmp_path, monkeypatch):
    """A MainWindow whose cache/session never touch the user's real files."""
    import core.cache as cache_module
    import core.report as report_module
    import core.session as session_module
    import gui.thumbnails as thumbnails_module
    from gui.main_window import MainWindow

    monkeypatch.setattr(cache_module, "DEFAULT_CACHE_PATH", tmp_path / "cache.sqlite3")
    monkeypatch.setattr(session_module, "SESSION_DIR", tmp_path / "sessions")
    # Scans write a JSON report; without this the suite litters the user's real
    # ~/.media_dup_review with reports for temp folders.
    monkeypatch.setattr(report_module, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(thumbnails_module, "THUMBNAIL_CACHE_DIR", tmp_path / "thumbs")
    return MainWindow()


def test_number_key_keeps_that_file_and_marks_the_rest(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    viewer.show_group(group)

    assert viewer.keep_nth(2) is True

    assert group.members[0].decision is Decision.DELETE
    assert group.members[1].decision is Decision.KEEP
    assert group.members[2].decision is Decision.DELETE
    assert group.has_keeper


def test_number_key_out_of_range_does_nothing(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg"])
    viewer.show_group(group)

    assert viewer.keep_nth(7) is False
    assert all(m.decision is Decision.UNDECIDED for m in group.members)


def test_apply_recommendation_from_the_viewer(qapp, make_group):
    from pathlib import Path

    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg"])
    group.recommended_keep = Path("/b.jpg")
    viewer.show_group(group)

    assert viewer.apply_recommendation() is True
    assert group.members[1].decision is Decision.KEEP
    assert group.members[0].decision is Decision.DELETE


def test_delete_whole_group_from_the_viewer(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    viewer.show_group(group)

    assert viewer.delete_group() is True
    assert all(m.decision is Decision.DELETE for m in group.members)
    assert not group.has_keeper


def test_delete_whole_group_needs_confirmation(qapp, tmp_path, monkeypatch, make_group):
    """Cancelling the warning must leave every decision untouched."""
    from PySide6.QtWidgets import QMessageBox

    window = _window(tmp_path, monkeypatch)
    group = make_group(["/a.jpg", "/b.jpg"])
    window.groups = [group]
    window.apply_filters()
    window.group_list.setCurrentRow(0)

    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.Cancel),
    )
    window.delete_whole_group()
    assert all(m.decision is Decision.UNDECIDED for m in group.members)

    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.Yes),
    )
    window.delete_whole_group()
    assert all(m.decision is Decision.DELETE for m in group.members)

    # And it lands on the undo stack like any other bulk action.
    window.undo_last()
    assert all(m.decision is Decision.UNDECIDED for m in group.members)
    window.close()


def test_review_summary_warns_before_emptying_a_group(qapp, tmp_path, monkeypatch, make_group):
    """The extra warning is the gate; declining it must delete nothing."""
    from PySide6.QtWidgets import QMessageBox

    from gui import dialogs

    window = _window(tmp_path, monkeypatch)
    group = make_group(["/a.jpg", "/b.jpg"])
    for member in group.members:
        member.decision = Decision.DELETE
    window.groups = [group]
    window.apply_filters()

    monkeypatch.setattr(
        dialogs.ReviewSummaryDialog, "exec",
        lambda self: dialogs.ReviewSummaryDialog.Accepted,
    )

    warned: list[str] = []

    def fake_warning(*args, **kwargs):
        warned.append(args[2] if len(args) > 2 else "")
        return QMessageBox.Cancel

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(fake_warning))
    # Would raise if the flow reached it -- it must not.
    monkeypatch.setattr(
        dialogs.FinalConfirmationDialog, "exec",
        lambda self: pytest.fail("final confirmation reached after declining"),
    )

    window.open_review_summary()
    assert warned, "no warning shown for a group that keeps no copy"
    assert "no copy of those files will remain" in warned[0]
    window.close()


def test_undo_reverts_a_single_decision(qapp, tmp_path, monkeypatch, make_group):
    window = _window(tmp_path, monkeypatch)
    group = make_group(["/a.jpg", "/b.jpg"])
    window.groups = [group]
    window.apply_filters()
    window.group_list.setCurrentRow(0)

    window.viewer.cards[0].keep_button.click()
    assert group.members[0].decision is Decision.KEEP

    window.undo_last()
    assert group.members[0].decision is Decision.UNDECIDED
    window.close()


def test_undo_reverts_a_bulk_apply(qapp, tmp_path, monkeypatch, make_group):
    from pathlib import Path

    window = _window(tmp_path, monkeypatch)
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    group.recommended_keep = Path("/a.jpg")
    window.groups = [group]
    window.apply_filters()
    window.group_list.setCurrentRow(0)

    window.apply_recommendation()
    assert group.members[1].decision is Decision.DELETE

    window.undo_last()
    assert all(m.decision is Decision.UNDECIDED for m in group.members)
    window.close()


def test_undo_with_empty_stack_is_harmless(qapp, tmp_path, monkeypatch):
    window = _window(tmp_path, monkeypatch)
    window.undo_last()          # must not raise
    window.close()


def test_next_undecided_skips_completed_groups(qapp, tmp_path, monkeypatch, make_group):
    window = _window(tmp_path, monkeypatch)
    first = make_group(["/a.jpg", "/b.jpg"], group_id=1)
    second = make_group(["/c.jpg", "/d.jpg"], group_id=2)
    third = make_group(["/e.jpg", "/f.jpg"], group_id=3)
    for member in second.members:
        member.decision = Decision.KEEP     # fully decided

    window.groups = [first, second, third]
    window.apply_filters()
    window.group_list.setCurrentRow(0)

    window.next_undecided()
    assert window.visible_groups[window.current_index] is third
    window.close()


def test_location_filter_separates_same_folder_from_spanning(qapp, tmp_path, monkeypatch, make_group):
    window = _window(tmp_path, monkeypatch)
    same = make_group(["/photos/a.jpg", "/photos/b.jpg"], group_id=1)
    spanning = make_group(["/photos/a.jpg", "/backup/a.jpg"], group_id=2)
    window.groups = [same, spanning]

    window.location_combo.setCurrentIndex(1)      # all in one folder
    assert window.visible_groups == [same]

    window.location_combo.setCurrentIndex(2)      # across folders
    assert window.visible_groups == [spanning]

    window.location_combo.setCurrentIndex(0)
    assert len(window.visible_groups) == 2
    window.close()


def test_sorting_by_file_count(qapp, tmp_path, monkeypatch, make_group):
    window = _window(tmp_path, monkeypatch)
    pair = make_group(["/a.jpg", "/b.jpg"], group_id=1, size=10_000)
    trio = make_group(["/c.jpg", "/d.jpg", "/e.jpg"], group_id=2, size=1)
    window.groups = [pair, trio]

    window.sort_combo.setCurrentIndex(1)          # most files first
    assert window.visible_groups[0] is trio

    window.sort_combo.setCurrentIndex(0)          # most space wasted first
    assert window.visible_groups[0] is pair
    window.close()


def test_decisions_are_saved_and_restored_across_windows(qapp, tmp_path, monkeypatch, make_group):
    import core.session as session_module

    window = _window(tmp_path, monkeypatch)
    window.scan_root = tmp_path / "photos"
    group = make_group(["/a.jpg", "/b.jpg"])
    window.groups = [group]
    window.apply_filters()
    window.group_list.setCurrentRow(0)

    window.viewer.cards[0].keep_button.click()
    window.viewer.cards[1].delete_button.click()
    window.close()

    data = session_module.load(tmp_path / "photos", directory=tmp_path / "sessions")
    assert data is not None and data["decision_count"] == 2

    fresh = make_group(["/a.jpg", "/b.jpg"])
    session_module.apply_to_groups([fresh], data)
    assert fresh.members[0].decision is Decision.KEEP
    assert fresh.members[1].decision is Decision.DELETE


def test_shortcuts_are_suppressed_while_typing(qapp, tmp_path, monkeypatch, make_group):
    """Single-key shortcuts must not fire into the search box."""
    window = _window(tmp_path, monkeypatch)
    group = make_group(["/a.jpg", "/b.jpg"])
    window.groups = [group]
    window.apply_filters()
    window.group_list.setCurrentRow(0)
    window.show()

    window.search_box.setFocus()
    qapp.processEvents()
    assert window._shortcut_blocked() is True

    window.viewer.setFocus()
    qapp.processEvents()
    assert window._shortcut_blocked() is False
    window.close()


def test_thumbnail_loader_caches_to_disk(qapp, tmp_path, image_factory):
    import time

    from core.models import MediaKind
    from gui.thumbnails import ThumbnailLoader, cache_key, cached_path

    path = image_factory("pic.png", color=(120, 60, 30))
    stat = path.stat()
    loader = ThumbnailLoader(directory=tmp_path / "thumbs")

    got: list[str] = []
    loader.ready.connect(lambda token, pixmap: got.append(token))
    loader.request("t1", path, MediaKind.IMAGE, stat.st_size, stat.st_mtime)

    deadline = time.monotonic() + 15
    while not got and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert got == ["t1"]
    key = cache_key(path, stat.st_size, stat.st_mtime)
    assert cached_path(key, directory=tmp_path / "thumbs").exists()


def test_cancelled_thumbnail_is_not_delivered(qapp, tmp_path, image_factory):
    import time

    from core.models import MediaKind
    from gui.thumbnails import ThumbnailLoader

    path = image_factory("pic.png")
    stat = path.stat()
    loader = ThumbnailLoader(directory=tmp_path / "thumbs")

    got: list[str] = []
    loader.ready.connect(lambda token, pixmap: got.append(token))
    loader.request("stale", path, MediaKind.IMAGE, stat.st_size, stat.st_mtime)
    loader.cancel("stale")

    loader.wait(10_000)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert got == [], "a cancelled thumbnail must not reach a dead widget"


def test_compare_dialog_opens_and_edits_decisions(qapp, image_factory, make_group):
    from gui.compare_view import CompareDialog

    first = image_factory("one.png", color=(90, 140, 60))
    second = image_factory("two.png", color=(60, 90, 200))
    group = make_group([str(first), str(second)])

    dialog = CompareDialog(group)
    assert len(dialog.panes) == 2

    dialog._decide(group.members[0], Decision.KEEP)
    assert group.members[0].decision is Decision.KEEP
    dialog.fit_all()
    dialog.close()


def test_exactly_one_card_carries_the_focus_marker(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    viewer.show_group(group)

    assert [c.is_focused for c in viewer.cards] == [True, False, False]

    viewer.focus_next()
    assert [c.is_focused for c in viewer.cards] == [False, True, False]

    viewer.focus_previous()
    assert [c.is_focused for c in viewer.cards] == [True, False, False]


def test_focus_wraps_around(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    viewer.show_group(make_group(["/a.jpg", "/b.jpg"]))

    viewer.focus_previous()
    assert viewer.cards[-1].is_focused


def test_deciding_moves_the_focus_marker_on(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg"])
    viewer.show_group(group)

    viewer.apply_to_focused(Decision.KEEP)

    assert viewer.cards[0].is_focused is False
    assert viewer.cards[1].is_focused is True


def test_focused_card_looks_different(qapp, make_group):
    """The marker has to be visible, not just tracked internally."""
    viewer = GroupViewer(InputConfig())
    viewer.show_group(make_group(["/a.jpg", "/b.jpg"]))

    focused = viewer.cards[0].styleSheet()
    unfocused = viewer.cards[1].styleSheet()

    assert focused != unfocused
    assert "5a9fd4" in focused, "focused card should carry the accent colour"


def test_clicking_a_card_moves_the_keyboard_focus(qapp, make_group):
    viewer = GroupViewer(InputConfig())
    group = make_group(["/a.jpg", "/b.jpg"])
    viewer.show_group(group)

    viewer._on_focus_requested(viewer.cards[1])

    assert viewer.cards[1].is_focused
    viewer.apply_to_focused(Decision.DELETE)
    assert group.members[1].decision is Decision.DELETE


def test_deletion_worker_runs_off_the_gui_thread(qapp, tmp_path):
    """A big deletion must not block the window."""
    import time

    from core.deletion import DeletionPlan
    from gui.worker import DeletionWorker

    targets = []
    for index in range(5):
        path = tmp_path / f"f{index}.bin"
        path.write_bytes(b"payload")
        targets.append(path)

    plan = DeletionPlan(paths=targets, total_bytes=35, group_count=1)
    worker = DeletionWorker(plan)

    trashed: list[str] = []
    import core.deletion as deletion_module

    original = deletion_module.execute_plan

    def fake_execute(plan, **kwargs):
        kwargs["trash"] = trashed.append
        return original(plan, **kwargs)

    import gui.worker as worker_module
    worker_module.execute_plan = fake_execute
    try:
        seen: list[tuple[int, int]] = []
        done: list[object] = []
        worker.progress.connect(lambda d, t, p: seen.append((d, t)))
        worker.finished_deletion.connect(done.append)
        worker.start()

        deadline = time.monotonic() + 20
        while not done and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        worker.wait(5000)
    finally:
        worker_module.execute_plan = original

    assert done, "the worker must report a result"
    assert done[0].success_count == 5
    assert len(trashed) == 5
    assert seen[-1] == (5, 5)
    assert all(p.exists() for p in targets), "trash was stubbed, so files remain"


def test_thumbnail_cache_is_trimmed_to_its_budget(tmp_path):
    from gui.thumbnails import prune_cache

    directory = tmp_path / "thumbs"
    (directory / "ab").mkdir(parents=True)
    made = []
    for index in range(10):
        path = directory / "ab" / f"{index:02d}aaaa.jpg"
        path.write_bytes(b"x" * 1000)
        os.utime(path, (1_000_000 + index, 1_000_000 + index))
        made.append(path)

    removed = prune_cache(directory=directory, max_bytes=5000)

    assert removed == 5
    survivors = sorted(p.name for p in (directory / "ab").glob("*.jpg"))
    assert survivors == sorted(p.name for p in made[5:]), "oldest go first"


def test_pruning_an_empty_cache_is_harmless(tmp_path):
    from gui.thumbnails import prune_cache

    assert prune_cache(directory=tmp_path / "missing", max_bytes=100) == 0
