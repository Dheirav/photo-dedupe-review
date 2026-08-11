"""Input bindings.  Pure data -- no Qt import, so these run headless."""

from __future__ import annotations

import json

from gui.input_config import DEFAULT_KEYS, DEFAULT_MOUSE, InputConfig, load, save


def test_defaults_are_single_keys():
    """Chords on every decision are real effort across thousands of files."""
    config = InputConfig()
    assert config.key_for("keep") == "K"
    assert config.key_for("delete") == "D"
    assert config.key_for("next_group") == "Right"
    assert config.key_for("prev_group") == "Left"
    assert config.key_for("skip_group") == "S"
    assert config.auto_advance is True


def test_new_review_actions_have_defaults():
    config = InputConfig()
    assert config.key_for("apply_recommendation") == "R"
    assert config.key_for("next_undecided") == "U"
    assert config.key_for("compare") == "C"
    # Undo keeps its conventional chord -- it is not a per-file action.
    assert config.key_for("undo") == "Ctrl+Z"


def test_default_mouse_gestures():
    config = InputConfig()
    assert config.gesture_for("keep") == "left_click"
    assert config.gesture_for("delete") == "right_click"
    assert config.gesture_for("next_group") == "double_click"
    assert config.gesture_for("prev_group") == "middle_click"
    assert config.gesture_for("skip_group") == "shift_left_click"


def test_reverse_gesture_lookup():
    config = InputConfig()
    assert config.action_for_gesture("right_click") == "delete"
    assert config.action_for_gesture("ctrl_left_click") == "compare"
    assert config.action_for_gesture("none") is None


def test_conflict_detection():
    clean = InputConfig()
    assert clean.conflicts() == []

    clashing = InputConfig(keys={**DEFAULT_KEYS, "delete": "K"})
    assert clashing.conflicts()


def test_round_trip_through_disk(tmp_path):
    path = tmp_path / "input.json"
    config = InputConfig(
        keys={**DEFAULT_KEYS, "keep": "K"},
        mouse={**DEFAULT_MOUSE, "keep": "ctrl_left_click"},
        auto_advance=False,
    )
    save(config, path)

    loaded = load(path)
    assert loaded.key_for("keep") == "K"
    assert loaded.gesture_for("keep") == "ctrl_left_click"
    assert loaded.auto_advance is False


def test_missing_file_yields_defaults(tmp_path):
    assert load(tmp_path / "absent.json").key_for("keep") == "K"


def test_corrupt_file_yields_defaults(tmp_path):
    path = tmp_path / "input.json"
    path.write_text("{not json")
    assert load(path).key_for("keep") == "K"


def test_partial_config_fills_in_defaults(tmp_path):
    path = tmp_path / "input.json"
    path.write_text(json.dumps({"keys": {"keep": "J"}}))

    loaded = load(path)
    assert loaded.key_for("keep") == "J"
    assert loaded.key_for("delete") == "D"


def test_unknown_gesture_is_ignored(tmp_path):
    path = tmp_path / "input.json"
    path.write_text(json.dumps({"mouse": {"keep": "quadruple_click"}}))
    assert load(path).gesture_for("keep") == "left_click"


def test_scan_workers_defaults_to_automatic():
    config = InputConfig()
    assert config.scan_workers == 0
    assert config.workers_or_none() is None


def test_explicit_worker_count_is_used():
    assert InputConfig(scan_workers=6).workers_or_none() == 6


def test_scan_workers_survives_a_round_trip(tmp_path):
    path = tmp_path / "input.json"
    save(InputConfig(scan_workers=12), path)
    assert load(path).scan_workers == 12


def test_nonsense_worker_counts_fall_back_to_automatic(tmp_path):
    path = tmp_path / "input.json"
    for bad in (-4, "eight", None, True):
        path.write_text(json.dumps({"scan_workers": bad}))
        assert load(path).scan_workers == 0


def test_absurd_worker_count_is_capped(tmp_path):
    from gui.input_config import MAX_SCAN_WORKERS

    path = tmp_path / "input.json"
    path.write_text(json.dumps({"scan_workers": 9999}))
    assert load(path).scan_workers == MAX_SCAN_WORKERS


def test_untouched_legacy_bindings_upgrade_to_the_new_defaults(tmp_path):
    """A settings file written before single-key defaults must not strand the
    user on the old chords."""
    path = tmp_path / "input.json"
    path.write_text(json.dumps({
        "version": 1,
        "keys": {
            "keep": "Ctrl+K", "delete": "Ctrl+D", "next_group": "Ctrl+Right",
            "prev_group": "Ctrl+Left", "skip_group": "Ctrl+N",
        },
    }))

    loaded = load(path)

    assert loaded.key_for("keep") == "K"
    assert loaded.key_for("delete") == "D"
    assert loaded.key_for("skip_group") == "S"


def test_deliberate_customisations_survive_the_upgrade(tmp_path):
    """Only bindings still sitting on an old default may be moved."""
    path = tmp_path / "input.json"
    path.write_text(json.dumps({
        "version": 1,
        "keys": {"keep": "F1", "delete": "Ctrl+D"},
    }))

    loaded = load(path)

    assert loaded.key_for("keep") == "F1", "a chosen binding must be preserved"
    assert loaded.key_for("delete") == "D", "an untouched default may be upgraded"


def test_a_file_written_by_this_version_is_left_alone(tmp_path):
    path = tmp_path / "input.json"
    save(InputConfig(keys={**DEFAULT_KEYS, "keep": "Ctrl+K"}), path)

    assert load(path).key_for("keep") == "Ctrl+K"


def test_saved_settings_record_their_version(tmp_path):
    from gui.input_config import SETTINGS_VERSION

    path = tmp_path / "input.json"
    save(InputConfig(), path)
    assert json.loads(path.read_text())["version"] == SETTINGS_VERSION


def test_nonsense_version_is_treated_as_legacy(tmp_path):
    path = tmp_path / "input.json"
    path.write_text(json.dumps({"version": "old", "keys": {"keep": "Ctrl+K"}}))
    assert load(path).key_for("keep") == "K"
