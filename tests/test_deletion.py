"""Safety invariants.  These are the tests that must never be relaxed."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.deletion import (
    DeletionPlan,
    DeletionRefused,
    build_plan,
    delete_marked,
    execute_plan,
    validate_group,
)
from core.models import Decision


class FakeTrash:
    """Stand-in for ``send2trash`` that records instead of deleting."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, path: str) -> None:
        self.calls.append(path)


def test_new_groups_have_no_preselected_decision(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    assert all(m.decision is Decision.UNDECIDED for m in group.members)
    assert not group.has_keeper


def test_deleting_every_file_in_a_group_is_refused(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    for member in group.members:
        member.decision = Decision.DELETE

    with pytest.raises(DeletionRefused):
        validate_group(group)
    with pytest.raises(DeletionRefused):
        build_plan([group])


def test_delete_without_an_explicit_keeper_is_refused(make_group):
    """Undecided is not the same as kept -- it must not satisfy the invariant."""
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    group.members[0].decision = Decision.DELETE
    # The other two are left UNDECIDED.

    with pytest.raises(DeletionRefused):
        build_plan([group])


def test_delete_with_a_keeper_is_allowed(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE

    plan = build_plan([group])
    assert plan.file_count == 1
    assert plan.paths == [Path("/b.jpg")]
    assert plan.group_count == 1


def test_one_bad_group_blocks_the_entire_batch(make_group):
    good = make_group(["/a.jpg", "/b.jpg"], group_id=1)
    good.members[0].decision = Decision.KEEP
    good.members[1].decision = Decision.DELETE

    bad = make_group(["/c.jpg", "/d.jpg"], group_id=2)
    for member in bad.members:
        member.decision = Decision.DELETE

    trash = FakeTrash()
    with pytest.raises(DeletionRefused):
        delete_marked([good, bad], confirmed=True, trash=trash)
    assert trash.calls == [], "nothing may be deleted when validation fails"


def test_execution_requires_explicit_confirmation():
    plan = DeletionPlan(paths=[Path("/a.jpg")], total_bytes=10, group_count=1)
    trash = FakeTrash()

    with pytest.raises(DeletionRefused):
        execute_plan(plan, confirmed=False, trash=trash)
    assert trash.calls == []

    outcome = execute_plan(plan, confirmed=True, trash=trash)
    assert outcome.success_count == 1
    # str(Path(...)) rather than a literal: the separator differs on Windows.
    assert trash.calls == [str(Path("/a.jpg"))]


def test_undecided_files_are_never_deleted(make_group):
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE
    # members[2] stays undecided.

    plan = build_plan([group])
    assert plan.paths == [Path("/b.jpg")]


def test_deletion_goes_through_send2trash_not_unlink(tmp_path, make_group, monkeypatch):
    """The real path must call send2trash; the file must survive a faked trash."""
    real_file = tmp_path / "dup.jpg"
    real_file.write_bytes(b"payload")
    keeper = tmp_path / "orig.jpg"
    keeper.write_bytes(b"payload")

    group = make_group([str(keeper), str(real_file)])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE

    called: list[str] = []

    def fake_send2trash(path: str) -> None:
        called.append(path)

    monkeypatch.setattr("send2trash.send2trash", fake_send2trash, raising=False)

    outcome = delete_marked([group], confirmed=True)
    assert called == [str(real_file)]
    assert real_file.exists(), "send2trash was stubbed, so the file must remain"
    assert outcome.bytes_freed == len(b"payload")


def test_failed_deletion_is_recorded_not_raised(make_group):
    group = make_group(["/keep.jpg", "/missing.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE

    def exploding_trash(path: str) -> None:
        raise OSError("device is read-only")

    outcome = delete_marked([group], confirmed=True, trash=exploding_trash)
    assert outcome.success_count == 0
    assert len(outcome.failed) == 1
    assert "read-only" in outcome.failed[0][1]


def test_group_with_no_deletions_is_valid_and_yields_empty_plan(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP

    validate_group(group)  # must not raise
    plan = build_plan([group])
    assert plan.is_empty

    trash = FakeTrash()
    outcome = delete_marked([group], confirmed=True, trash=trash)
    assert outcome.success_count == 0
    assert trash.calls == []


def test_missing_send2trash_refuses_rather_than_deleting_permanently(monkeypatch):
    """The promise is the Recycle Bin. Without it, refuse -- never os.remove."""
    import builtins

    plan = DeletionPlan(paths=[Path("/a.jpg")], total_bytes=10, group_count=1)
    real_import = builtins.__import__

    def no_send2trash(name, *args, **kwargs):
        if name == "send2trash":
            raise ImportError("No module named 'send2trash'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_send2trash)

    with pytest.raises(DeletionRefused, match="send2trash is not installed"):
        execute_plan(plan, confirmed=True)


def test_deletion_reports_progress():
    plan = DeletionPlan(
        paths=[Path(f"/f{i}.jpg") for i in range(5)], total_bytes=50, group_count=1
    )
    seen: list[tuple[int, int]] = []

    execute_plan(
        plan, confirmed=True, trash=FakeTrash(),
        progress=lambda done, total, path: seen.append((done, total)),
    )

    assert seen == [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)]


def test_deletion_can_be_stopped_partway():
    """Files already trashed stay trashed; the rest are left alone."""
    plan = DeletionPlan(
        paths=[Path(f"/f{i}.jpg") for i in range(10)], total_bytes=100, group_count=1
    )
    trash = FakeTrash()
    calls = {"n": 0}

    def cancel_after_three() -> bool:
        calls["n"] += 1
        return calls["n"] > 3

    outcome = execute_plan(
        plan, confirmed=True, trash=trash, should_cancel=cancel_after_three
    )

    assert outcome.cancelled
    assert outcome.success_count == 3
    assert len(trash.calls) == 3


def test_cancelling_before_the_first_file_deletes_nothing():
    plan = DeletionPlan(paths=[Path("/a.jpg")], total_bytes=10, group_count=1)
    trash = FakeTrash()

    outcome = execute_plan(plan, confirmed=True, trash=trash, should_cancel=lambda: True)

    assert outcome.cancelled
    assert trash.calls == []
