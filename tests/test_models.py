from __future__ import annotations

from pathlib import Path

from core.models import Decision, MediaKind


def test_group_starts_undecided_and_without_a_keeper(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    assert not group.is_fully_decided
    assert not group.has_keeper
    assert group.reclaimable_bytes == 0


def test_reclaimable_bytes_counts_only_deletions(make_group):
    group = make_group(["/a.jpg", "/b.jpg", "/c.jpg"], size=250)
    group.members[0].decision = Decision.KEEP
    group.members[1].decision = Decision.DELETE

    assert group.reclaimable_bytes == 250  # the undecided file is not counted


def test_fully_decided_requires_every_member(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    group.members[0].decision = Decision.KEEP
    assert not group.is_fully_decided

    group.members[1].decision = Decision.DELETE
    assert group.is_fully_decided


def test_member_lookup_by_path(make_group):
    group = make_group(["/a.jpg", "/b.jpg"])
    assert group.member_for(Path("/b.jpg")) is group.members[1]
    assert group.member_for(Path("/nope.jpg")) is None


def test_resolution_and_cache_key(make_media):
    media = make_media("/a.jpg", size=42, mtime=99.0, width=1920, height=1080)
    assert media.resolution == 1920 * 1080
    assert media.cache_key() == (str(Path("/a.jpg")), 42, 99.0)

    unknown = make_media("/b.jpg")
    assert unknown.resolution == 0


def test_scan_result_totals(make_group):
    from core.models import ScanResult

    groups = [make_group(["/a.jpg", "/b.jpg"], size=100)]
    result = ScanResult(root=Path("/x"), groups=groups, scanned_files=2)
    assert result.duplicate_file_count == 2
    assert result.total_group_bytes == 200


def test_media_kind_values():
    assert MediaKind.IMAGE.value == "image"
    assert Decision.UNDECIDED.value == "undecided"
