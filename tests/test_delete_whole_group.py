"""Deleting a group outright -- the one case with no keeper left behind.

The keeper invariant still holds by default; these tests pin the shape of the
opt-in that lifts it, and check that the opt-in cannot be reached by accident.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core import bulk
from core.deletion import (
    DeletionRefused,
    build_plan,
    delete_marked,
    empties_group,
    validate_group,
)
from core.models import Decision


class FakeTrash:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, path: str) -> None:
        self.calls.append(path)


def _mark_all(group, decision=Decision.DELETE):
    for member in group.members:
        member.decision = decision


# --- the opt-in ---------------------------------------------------------


def test_default_still_refuses_to_empty_a_group(make_group):
    """The flag must be opt-in; forgetting it keeps the old, safe behaviour."""
    group = make_group(["/a.jpg", "/b.jpg"])
    _mark_all(group)

    with pytest.raises(DeletionRefused):
        validate_group(group)
    with pytest.raises(DeletionRefused):
        build_plan([group])


def test_opting_in_allows_a_fully_marked_group(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    _mark_all(group)

    validate_group(group, allow_empty_groups=True)  # must not raise
    plan = build_plan([group], allow_empty_groups=True)
    assert plan.file_count == 2
    assert plan.paths == [Path("/a.jpg"), Path("/b.jpg")]


def test_opting_in_does_not_excuse_a_half_finished_group(make_group):
    """An UNDECIDED member means the review is not finished, flag or not.

    This is the important limit on the opt-in: it permits "I decided to bin all
    of these", never "whatever is marked so far, plus don't ask about a keeper".
    """
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    group.members[0].decision = Decision.DELETE
    group.members[1].decision = Decision.DELETE
    # members[2] left UNDECIDED.

    with pytest.raises(DeletionRefused):
        build_plan([group], allow_empty_groups=True)


def test_undecided_files_are_never_trashed_even_with_the_flag(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE

    trash = FakeTrash()
    delete_marked([group], confirmed=True, trash=trash, allow_empty_groups=True)
    assert trash.calls == [str(Path("/b.jpg"))]


def test_confirmation_is_still_required(make_group):
    """The flag lifts the keeper rule and nothing else."""
    group = make_group(["/a.jpg", "/b.jpg"])
    _mark_all(group)

    with pytest.raises(DeletionRefused):
        delete_marked([group], confirmed=False, trash=FakeTrash(), allow_empty_groups=True)


# --- reporting emptied groups -------------------------------------------


def test_plan_reports_which_groups_keep_no_copy(make_group):
    doomed = make_group(["/a.jpg", "/b.jpg"], group_id=1)
    _mark_all(doomed)

    normal = make_group(["/c.jpg", "/d.jpg"], group_id=2)
    normal.members[0].decision = Decision.KEEP
    normal.members[1].decision = Decision.DELETE

    plan = build_plan([doomed, normal], allow_empty_groups=True)
    assert plan.emptied_groups == [1]
    assert plan.file_count == 3


def test_plan_reports_nothing_when_every_group_keeps_a_copy(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE

    assert build_plan([group]).emptied_groups == []


def test_empties_group_predicate(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    assert not empties_group(group)

    group.members[0].decision = Decision.DELETE
    assert not empties_group(group)

    group.members[1].decision = Decision.DELETE
    assert empties_group(group)


# --- the bulk action ----------------------------------------------------


def test_delete_group_marks_every_member(make_group):
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])

    outcome = bulk.delete_group(group)
    assert all(m.decision is Decision.DELETE for m in group.members)
    assert outcome.marked_for_deletion == 3
    assert outcome.groups_touched == 1
    assert not group.has_keeper


def test_delete_group_is_undoable(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP

    outcome = bulk.delete_group(group)
    assert all(m.decision is Decision.DELETE for m in group.members)

    bulk.undo(outcome)
    assert group.members[0].decision is Decision.KEEP
    assert group.members[1].decision is Decision.UNDECIDED


def test_delete_group_deletes_nothing_by_itself(make_group, tmp_path):
    """The action sets decisions only -- the files must still be on disk."""
    real = tmp_path / "photo.jpg"
    real.write_bytes(b"x")
    group = make_group([str(real)])

    bulk.delete_group(group)
    assert real.exists()


def test_bulk_across_groups_never_empties_one(make_group):
    """apply_recommendation_to_all must keep leaving a keeper in every group."""
    groups = [make_group(["/a.jpg", "/b.jpg"], group_id=1)]
    groups[0].recommended_keep = Path("/a.jpg")

    bulk.apply_recommendation_to_all(groups)
    for group in groups:
        assert group.has_keeper
    build_plan(groups)  # must not raise even without the flag
