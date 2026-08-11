"""Bulk review actions must speed up review without weakening any safety rule."""

from __future__ import annotations

from pathlib import Path

import pytest

from core import bulk
from core.deletion import DeletionRefused, build_plan
from core.models import Decision


def test_apply_recommendation_keeps_the_starred_file(make_group):
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    group.recommended_keep = Path("/b.jpg")

    outcome = bulk.apply_recommendation(group)

    assert group.members[0].decision is Decision.DELETE
    assert group.members[1].decision is Decision.KEEP
    assert group.members[2].decision is Decision.DELETE
    assert outcome.groups_touched == 1
    assert outcome.marked_for_deletion == 2


def test_a_bulk_applied_group_always_survives_deletion_validation(make_group):
    """The whole point: it must never produce a group with nothing kept."""
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    group.recommended_keep = Path("/a.jpg")

    bulk.apply_recommendation(group)

    assert group.has_keeper
    plan = build_plan([group])          # must not raise
    assert plan.file_count == 2


def test_group_without_a_recommendation_is_left_alone(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.recommended_keep = None

    outcome = bulk.apply_recommendation(group)

    assert outcome.is_empty
    assert all(m.decision is Decision.UNDECIDED for m in group.members)


def test_keeping_a_file_outside_the_group_is_refused(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])

    with pytest.raises(ValueError):
        bulk.keep_one(group, Path("/elsewhere.jpg"))

    assert all(m.decision is Decision.UNDECIDED for m in group.members)


def test_undo_restores_every_previous_decision(make_group):
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    group.recommended_keep = Path("/a.jpg")
    group.members[2].decision = Decision.KEEP     # a considered decision

    outcome = bulk.apply_recommendation(group)
    assert group.members[2].decision is Decision.DELETE

    bulk.undo(outcome)

    assert group.members[0].decision is Decision.UNDECIDED
    assert group.members[1].decision is Decision.UNDECIDED
    assert group.members[2].decision is Decision.KEEP, "prior decision came back"


def test_bulk_apply_skips_groups_the_user_already_touched(make_group):
    untouched = make_group(["/a.jpg", "/b.jpg"], group_id=1)
    untouched.recommended_keep = Path("/a.jpg")

    touched = make_group(["/c.jpg", "/d.jpg"], group_id=2)
    touched.recommended_keep = Path("/c.jpg")
    touched.members[1].decision = Decision.KEEP   # user chose the other one

    outcome = bulk.apply_recommendation_to_all([untouched, touched])

    assert outcome.groups_touched == 1
    assert untouched.members[0].decision is Decision.KEEP
    assert touched.members[0].decision is Decision.UNDECIDED
    assert touched.members[1].decision is Decision.KEEP


def test_bulk_apply_can_be_told_to_include_decided_groups(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.recommended_keep = Path("/a.jpg")
    group.members[1].decision = Decision.KEEP

    outcome = bulk.apply_recommendation_to_all([group], only_undecided=False)

    assert outcome.groups_touched == 1
    assert group.members[0].decision is Decision.KEEP
    assert group.members[1].decision is Decision.DELETE


def test_preview_matches_what_apply_actually_does(make_group):
    groups = []
    for index in range(3):
        group = make_group(
            [f"/g{index}_a.jpg", f"/g{index}_b.jpg", f"/g{index}_c.jpg"],
            group_id=index, size=100,
        )
        group.recommended_keep = Path(f"/g{index}_a.jpg")
        groups.append(group)

    predicted_groups, predicted_files, predicted_bytes = bulk.preview_recommendation_to_all(groups)
    outcome = bulk.apply_recommendation_to_all(groups)

    assert predicted_groups == outcome.groups_touched == 3
    assert predicted_files == outcome.marked_for_deletion == 6
    assert predicted_bytes == outcome.bytes_marked == 600


def test_preview_changes_nothing(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.recommended_keep = Path("/a.jpg")

    bulk.preview_recommendation_to_all([group])

    assert all(m.decision is Decision.UNDECIDED for m in group.members)


def test_bulk_apply_never_leaves_a_group_undeletable(make_group):
    groups = []
    for index in range(4):
        group = make_group([f"/g{index}_a.jpg", f"/g{index}_b.jpg"], group_id=index)
        group.recommended_keep = Path(f"/g{index}_a.jpg")
        groups.append(group)

    bulk.apply_recommendation_to_all(groups)

    for group in groups:
        assert group.has_keeper
    build_plan(groups)  # must not raise


def test_clear_group_resets_to_undecided(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE

    outcome = bulk.clear_group(group)

    assert all(m.decision is Decision.UNDECIDED for m in group.members)
    bulk.undo(outcome)
    assert group.members[0].decision is Decision.KEEP


def test_bulk_actions_do_not_delete_anything(make_group, monkeypatch):
    """Nothing in core.bulk may reach send2trash."""
    group = make_group(["/a.jpg", "/b.jpg"])
    group.recommended_keep = Path("/a.jpg")

    def explode(path):
        raise AssertionError("bulk actions must never trash a file")

    monkeypatch.setattr("send2trash.send2trash", explode, raising=False)

    bulk.apply_recommendation(group)
    bulk.apply_recommendation_to_all([group], only_undecided=False)
    bulk.clear_group(group)


def test_deletion_still_refuses_a_group_bulk_left_with_no_keeper(make_group):
    """Belt and braces: if a group somehow has no keeper, deletion still refuses."""
    group = make_group(["/a.jpg", "/b.jpg"])
    for member in group.members:
        member.decision = Decision.DELETE

    with pytest.raises(DeletionRefused):
        build_plan([group])
