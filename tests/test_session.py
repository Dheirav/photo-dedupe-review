"""Resumable review sessions."""

from __future__ import annotations

import json
from pathlib import Path

from core import session
from core.models import Decision


def test_nothing_saved_when_no_decisions_were_made(tmp_path, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    assert session.save("/photos", [group], directory=tmp_path) is None
    assert session.load("/photos", directory=tmp_path) is None


def test_round_trip_restores_decisions(tmp_path, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE

    assert session.save("/photos", [group], directory=tmp_path) is not None

    fresh = make_group(["/a.jpg", "/b.jpg"])
    data = session.load("/photos", directory=tmp_path)
    outcome = session.apply_to_groups([fresh], data)

    assert outcome.restored == 2
    assert fresh.members[0].decision is Decision.KEEP
    assert fresh.members[1].decision is Decision.DELETE


def test_undecided_files_are_never_stored(tmp_path, make_group):
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"])
    group.members[0].decision = Decision.KEEP

    session.save("/photos", [group], directory=tmp_path)
    data = session.load("/photos", directory=tmp_path)

    # str(Path(...)) not a literal: the separator differs on Windows.
    assert list(data["decisions"]) == [str(Path("/a.jpg"))]
    assert data["decision_count"] == 1


def test_edited_file_does_not_get_a_stale_decision(tmp_path, make_group):
    """A decision was made about different content -- it must not be re-applied."""
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE
    session.save("/photos", [group], directory=tmp_path)

    fresh = make_group(["/a.jpg", "/b.jpg"])
    fresh.members[1].file.mtime += 500  # edited since the decision

    outcome = session.apply_to_groups([fresh], session.load("/photos", directory=tmp_path))

    assert outcome.restored == 1
    assert outcome.skipped_changed == 1
    assert fresh.members[0].decision is Decision.KEEP
    assert fresh.members[1].decision is Decision.UNDECIDED


def test_files_gone_since_the_session_are_reported(tmp_path, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    for member in group.members:
        member.decision = Decision.KEEP
    session.save("/photos", [group], directory=tmp_path)

    smaller = make_group(["/a.jpg"])
    outcome = session.apply_to_groups([smaller], session.load("/photos", directory=tmp_path))

    assert outcome.restored == 1
    assert outcome.skipped_missing == 1


def test_two_roots_do_not_collide(tmp_path, make_group):
    first = make_group(["/a.jpg", "/b.jpg"])
    first.members[0].decision = Decision.KEEP
    second = make_group(["/x.jpg", "/y.jpg"])
    second.members[0].decision = Decision.DELETE
    second.members[1].decision = Decision.KEEP

    session.save("/photos/one", [first], directory=tmp_path)
    session.save("/photos/two", [second], directory=tmp_path)

    assert len(session.load("/photos/one", directory=tmp_path)["decisions"]) == 1
    assert len(session.load("/photos/two", directory=tmp_path)["decisions"]) == 2


def test_saving_again_with_no_decisions_removes_the_session(tmp_path, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    session.save("/photos", [group], directory=tmp_path)
    assert session.load("/photos", directory=tmp_path) is not None

    group.members[0].decision = Decision.UNDECIDED
    assert session.save("/photos", [group], directory=tmp_path) is None
    assert session.load("/photos", directory=tmp_path) is None


def test_corrupt_session_file_is_ignored(tmp_path):
    path = session.session_path("/photos", directory=tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json")

    assert session.load("/photos", directory=tmp_path) is None


def test_session_from_a_future_version_is_ignored(tmp_path):
    path = session.session_path("/photos", directory=tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 999, "decisions": {"/a.jpg": {}}}))

    assert session.load("/photos", directory=tmp_path) is None


def test_clear_removes_the_session(tmp_path, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    session.save("/photos", [group], directory=tmp_path)

    assert session.clear("/photos", directory=tmp_path) is True
    assert session.clear("/photos", directory=tmp_path) is False
    assert session.load("/photos", directory=tmp_path) is None


def test_restoring_cannot_invent_a_decision(tmp_path, make_group):
    """Only paths explicitly stored may come back decided."""
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    session.save("/photos", [group], directory=tmp_path)

    fresh = make_group(["/a.jpg", "/b.jpg", "/unrelated.jpg"])
    session.apply_to_groups([fresh], session.load("/photos", directory=tmp_path))

    assert fresh.members[0].decision is Decision.KEEP
    assert fresh.members[1].decision is Decision.UNDECIDED
    assert fresh.members[2].decision is Decision.UNDECIDED


def test_notes_survive_a_round_trip(tmp_path, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    key = session.group_key(group)

    session.save("/photos", [group], notes={key: "the left one is the RAW"}, directory=tmp_path)
    data = session.load("/photos", directory=tmp_path)

    assert session.notes_from(data) == {key: "the left one is the RAW"}


def test_notes_alone_are_worth_saving(tmp_path, make_group):
    """A note is user work even with no decisions yet."""
    group = make_group(["/a.jpg", "/b.jpg"])
    key = session.group_key(group)

    assert session.save("/photos", [group], notes={key: "check later"}, directory=tmp_path)
    assert session.load("/photos", directory=tmp_path)["notes"] == {key: "check later"}


def test_notes_for_vanished_groups_are_dropped(tmp_path, make_group):
    """Otherwise the session file grows forever across rescans."""
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP

    session.save(
        "/photos", [group],
        notes={session.group_key(group): "keep", "deadbeefdeadbeef": "orphan"},
        directory=tmp_path,
    )
    notes = session.notes_from(session.load("/photos", directory=tmp_path))

    assert list(notes) == [session.group_key(group)]


def test_empty_notes_are_not_stored(tmp_path, make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP

    session.save("/photos", [group], notes={session.group_key(group): "   "}, directory=tmp_path)

    assert session.load("/photos", directory=tmp_path)["notes"] == {}


def test_group_key_is_stable_and_membership_specific(make_group):
    a = make_group(["/a.jpg", "/b.jpg"])
    same = make_group(["/b.jpg", "/a.jpg"])     # order must not matter
    different = make_group(["/a.jpg", "/c.jpg"])

    assert session.group_key(a) == session.group_key(same)
    assert session.group_key(a) != session.group_key(different)
