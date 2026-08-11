from __future__ import annotations

from pathlib import Path

from core.grouping import UnionFind, build_groups, recommend_keeper
from core.models import Decision, MatchKind, MediaKind


def test_union_find_clusters_transitively():
    union = UnionFind(5)
    union.union(0, 1)
    union.union(1, 2)
    union.union(3, 4)

    clusters = sorted(sorted(v) for v in union.clusters().values())
    assert clusters == [[0, 1, 2], [3, 4]]


def test_exact_duplicates_group_by_sha256(make_media):
    files = [
        make_media("/a.jpg", sha256="aaa"),
        make_media("/b.jpg", sha256="aaa"),
        make_media("/c.jpg", sha256="bbb"),
    ]
    groups = build_groups(files)

    assert len(groups) == 1
    assert len(groups[0]) == 2
    assert groups[0].match_kind is MatchKind.EXACT
    assert groups[0].confidence == 1.0


def test_every_new_member_starts_undecided(make_media):
    files = [make_media("/a.jpg", sha256="x"), make_media("/b.jpg", sha256="x")]
    group = build_groups(files)[0]
    assert all(m.decision is Decision.UNDECIDED for m in group.members)


def test_identical_files_stay_exact_despite_matching_hashes(make_media):
    """Byte-identical files are perceptually identical too -- the weaker
    perceptual link must not downgrade the group's classification."""
    files = [
        make_media("/a.jpg", sha256="same", phash="0" * 16, dhash="0" * 16),
        make_media("/b.jpg", sha256="same", phash="0" * 16, dhash="0" * 16),
    ]
    group = build_groups(files)[0]

    assert group.match_kind is MatchKind.EXACT
    assert group.confidence == 1.0


def test_perceptual_matches_cluster_transitively(make_media):
    files = [
        make_media("/a.jpg", sha256="1", phash="0000000000000000", dhash="0000000000000000"),
        make_media("/b.jpg", sha256="2", phash="0000000000000001", dhash="0000000000000001"),
        make_media("/c.jpg", sha256="3", phash="0000000000000003", dhash="0000000000000003"),
    ]
    groups = build_groups(files)

    assert len(groups) == 1
    assert len(groups[0]) == 3
    assert groups[0].match_kind is MatchKind.PERCEPTUAL


def test_singletons_are_not_returned(make_media):
    files = [
        make_media("/a.jpg", sha256="1", phash="0" * 16, dhash="0" * 16),
        make_media("/b.jpg", sha256="2", phash="f" * 16, dhash="f" * 16),
    ]
    assert build_groups(files) == []


def test_files_with_errors_are_excluded(make_media):
    files = [
        make_media("/a.jpg", sha256="x"),
        make_media("/b.jpg", sha256="x"),
        make_media("/broken.jpg", sha256="x", error="unreadable"),
    ]
    group = build_groups(files)[0]
    assert len(group) == 2
    assert Path("/broken.jpg") not in [m.path for m in group.members]


def test_recommendation_prefers_higher_resolution(make_media):
    small = make_media("/small.jpg", width=100, height=100, size=500)
    large = make_media("/large.jpg", width=4000, height=3000, size=400)
    assert recommend_keeper([small, large]) == Path("/large.jpg")


def test_recommendation_is_only_advisory(make_media):
    files = [
        make_media("/a.jpg", sha256="x", width=100, height=100),
        make_media("/b.jpg", sha256="x", width=4000, height=3000),
    ]
    group = build_groups(files)[0]

    assert group.recommended_keep == Path("/b.jpg")
    # The recommendation must not have set anybody's decision.
    assert all(m.decision is Decision.UNDECIDED for m in group.members)
    assert not group.has_keeper


def test_recommendation_handles_empty_input():
    assert recommend_keeper([]) is None


def test_mixed_links_downgrade_group_to_similarity_match(make_media):
    files = [
        make_media("/a.jpg", sha256="same", phash="0" * 16, dhash="0" * 16),
        make_media("/b.jpg", sha256="same", phash="0" * 16, dhash="0" * 16),
        make_media("/c.jpg", sha256="other", phash="0000000000000001", dhash="0000000000000001"),
    ]
    group = build_groups(files)[0]
    assert len(group) == 3
    assert group.match_kind is MatchKind.PERCEPTUAL
    assert group.confidence < 1.0


def test_videos_group_on_frame_hash_and_duration(make_media):
    files = [
        make_media("/a.mp4", kind=MediaKind.VIDEO, sha256="1", phash="0" * 16, duration=30.0),
        make_media("/b.mp4", kind=MediaKind.VIDEO, sha256="2", phash="0" * 16, duration=30.5),
        make_media("/c.mp4", kind=MediaKind.VIDEO, sha256="3", phash="0" * 16, duration=300.0),
    ]
    groups = build_groups(files)

    assert len(groups) == 1
    assert len(groups[0]) == 2
    assert groups[0].match_kind is MatchKind.VIDEO_FRAME


def test_groups_are_ordered_by_reclaimable_size(make_media):
    files = [
        make_media("/small1.jpg", sha256="s", size=10),
        make_media("/small2.jpg", sha256="s", size=10),
        make_media("/big1.jpg", sha256="b", size=5000),
        make_media("/big2.jpg", sha256="b", size=5000),
    ]
    groups = build_groups(files)
    assert groups[0].group_id == 1
    assert groups[0].files[0].size == 5000


def test_recommendation_explains_itself(make_media):
    files = [
        make_media("/small.jpg", width=100, height=100, size=500),
        make_media("/large.jpg", width=4000, height=3000, size=400),
    ]
    group = build_groups([
        make_media("/small.jpg", sha256="x", width=100, height=100),
        make_media("/large.jpg", sha256="x", width=4000, height=3000),
    ])[0]

    assert group.recommended_keep == Path("/large.jpg")
    assert group.recommendation_reason == "highest resolution"


def test_reason_falls_back_when_resolution_ties(make_media):
    from core.grouping import explain_recommendation

    files = [
        make_media("/a.jpg", width=100, height=100, size=900),
        make_media("/b.jpg", width=100, height=100, size=100),
    ]
    assert explain_recommendation(files[0], files) == "largest file"


def test_reason_uses_oldest_copy_when_size_and_resolution_tie(make_media):
    from core.grouping import explain_recommendation

    files = [
        make_media("/old.jpg", width=100, height=100, size=100, created_ts=1000.0),
        make_media("/new.jpg", width=100, height=100, size=100, created_ts=9000.0),
    ]
    assert explain_recommendation(files[0], files) == "oldest copy"


def test_reason_is_honest_when_nothing_distinguishes(make_media):
    from core.grouping import explain_recommendation

    files = [
        make_media("/a.jpg", width=100, height=100, size=100, created_ts=5.0),
        make_media("/b.jpg", width=100, height=100, size=100, created_ts=5.0),
    ]
    assert explain_recommendation(files[0], files) == "first by name (all else equal)"


def test_recommendation_prefers_creation_time_over_mtime(make_media):
    """mtime is bumped by any re-save; creation time is the better signal."""
    from core.grouping import recommend_keeper

    original = make_media("/original.jpg", size=100, created_ts=1000.0, mtime=9000.0)
    copy = make_media("/copy.jpg", size=100, created_ts=8000.0, mtime=2000.0)

    assert recommend_keeper([original, copy]) == Path("/original.jpg")


def test_flat_images_group_by_colour(make_media):
    """Two scans of the same blank page are duplicates even without a pHash."""
    files = [
        make_media("/blank1.png", sha256="a", is_low_detail=True, avg_color=(250, 250, 250)),
        make_media("/blank2.png", sha256="b", is_low_detail=True, avg_color=(247, 249, 250)),
        make_media("/dark.png", sha256="c", is_low_detail=True, avg_color=(10, 10, 10)),
    ]
    groups = build_groups(files)

    assert len(groups) == 1
    assert {m.path.name for m in groups[0].members} == {"blank1.png", "blank2.png"}
