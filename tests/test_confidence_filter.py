"""Filtering and sorting the group list by confidence.

Confidence is the number that decides how much scrutiny a group deserves, so
the bands must partition cleanly -- a group that shows up under two different
bands makes "I have reviewed all the low-confidence ones" untrue.
"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from gui.main_window import CONFIDENCE_FILTERS, SORTS  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def _window(tmp_path, monkeypatch):
    import core.cache as cache_module
    import core.report as report_module
    import core.session as session_module
    import gui.thumbnails as thumbnails_module
    from gui.main_window import MainWindow

    monkeypatch.setattr(cache_module, "DEFAULT_CACHE_PATH", tmp_path / "cache.sqlite3")
    monkeypatch.setattr(session_module, "SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(report_module, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(thumbnails_module, "THUMBNAIL_CACHE_DIR", tmp_path / "thumbs")
    return MainWindow()


def _index_of(label_fragment: str, options) -> int:
    for index, option in enumerate(options):
        if label_fragment in option[0]:
            return index
    raise AssertionError(f"no option matching {label_fragment!r}")


@pytest.fixture
def window_with_confidences(qapp, tmp_path, monkeypatch, make_group):
    """One group per confidence of interest, so bands can be checked by id."""
    window = _window(tmp_path, monkeypatch)
    scores = {1: 1.0, 2: 0.95, 3: 0.90, 4: 0.80, 5: 0.70, 6: 0.55, 7: 0.20}
    groups = []
    for group_id, score in scores.items():
        group = make_group([f"/g{group_id}a.jpg", f"/g{group_id}b.jpg"], group_id=group_id)
        group.confidence = score
        groups.append(group)
    window.groups = groups
    window.apply_filters()
    yield window
    window.close()


def _visible_ids(window) -> list[int]:
    return [g.group_id for g in window.visible_groups]


# --- the bands ----------------------------------------------------------


def test_any_confidence_shows_everything(window_with_confidences):
    window = window_with_confidences
    window.confidence_combo.setCurrentIndex(_index_of("Any", CONFIDENCE_FILTERS))
    assert sorted(_visible_ids(window)) == [1, 2, 3, 4, 5, 6, 7]


def test_certain_band_shows_only_perfect_scores(window_with_confidences):
    window = window_with_confidences
    window.confidence_combo.setCurrentIndex(_index_of("Certain", CONFIDENCE_FILTERS))
    assert _visible_ids(window) == [1]


def test_high_band_includes_one_but_not_below_its_floor(window_with_confidences):
    window = window_with_confidences
    window.confidence_combo.setCurrentIndex(_index_of("High", CONFIDENCE_FILTERS))
    assert sorted(_visible_ids(window)) == [1, 2, 3]  # 1.00, 0.95, 0.90


def test_medium_band_stops_below_the_high_band(window_with_confidences):
    window = window_with_confidences
    window.confidence_combo.setCurrentIndex(_index_of("Medium", CONFIDENCE_FILTERS))
    # 0.90 belongs to High, not here; 0.70 is the inclusive floor.
    assert sorted(_visible_ids(window)) == [4, 5]  # 0.80, 0.70


def test_low_band_catches_what_needs_checking(window_with_confidences):
    window = window_with_confidences
    window.confidence_combo.setCurrentIndex(_index_of("Low", CONFIDENCE_FILTERS))
    assert sorted(_visible_ids(window)) == [6, 7]  # 0.55, 0.20


def test_bands_below_any_partition_the_groups_exactly_once(window_with_confidences):
    """No group may fall through the bands, and none may appear in two."""
    window = window_with_confidences
    seen: list[int] = []
    for index, (label, _, _) in enumerate(CONFIDENCE_FILTERS):
        if label.startswith("Any") or label.startswith("Certain"):
            continue  # "Any" is everything; "Certain" is a subset of High.
        window.confidence_combo.setCurrentIndex(index)
        seen.extend(_visible_ids(window))

    assert sorted(seen) == [1, 2, 3, 4, 5, 6, 7]
    assert len(seen) == len(set(seen)), "a group appeared in more than one band"


# --- interaction with the other filters ---------------------------------


def test_confidence_combines_with_the_undecided_filter(window_with_confidences, make_group):
    from core.models import Decision

    window = window_with_confidences
    # Settle the 0.20 group; it should drop out of "only undecided".
    for member in window.groups[-1].members:
        member.decision = Decision.KEEP

    window.confidence_combo.setCurrentIndex(_index_of("Low", CONFIDENCE_FILTERS))
    window.undecided_only.setCurrentIndex(1)  # only undecided
    assert _visible_ids(window) == [6]


def test_filtering_to_nothing_clears_the_viewer(qapp, tmp_path, monkeypatch, make_group):
    window = _window(tmp_path, monkeypatch)
    group = make_group(["/a.jpg", "/b.jpg"])
    group.confidence = 1.0
    window.groups = [group]
    window.apply_filters()

    window.confidence_combo.setCurrentIndex(_index_of("Low", CONFIDENCE_FILTERS))
    assert window.visible_groups == []
    assert window.viewer.group is None
    assert "No groups match" in window.group_header.text()
    window.close()


# --- sorting ------------------------------------------------------------


def test_sort_lowest_confidence_first(window_with_confidences):
    window = window_with_confidences
    window.sort_combo.setCurrentIndex(_index_of("Lowest confidence", SORTS))
    scores = [g.confidence for g in window.visible_groups]
    assert scores == sorted(scores)
    assert window.visible_groups[0].confidence == 0.20


def test_sort_highest_confidence_first(window_with_confidences):
    window = window_with_confidences
    window.sort_combo.setCurrentIndex(_index_of("Highest confidence", SORTS))
    scores = [g.confidence for g in window.visible_groups]
    assert scores == sorted(scores, reverse=True)
    assert window.visible_groups[0].confidence == 1.0


def test_confidence_is_visible_on_the_row(window_with_confidences):
    """Sorting by a number the user cannot see is not worth much."""
    window = window_with_confidences
    window.sort_combo.setCurrentIndex(_index_of("Lowest confidence", SORTS))
    assert "0.20" in window.group_list.item(0).text()
