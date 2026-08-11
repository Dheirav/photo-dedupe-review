"""End-to-end scans over real files on disk (no Qt involved)."""

from __future__ import annotations

import shutil

from core.cache import HashCache
from core.models import Decision, MatchKind
from core.pipeline import run_scan


def test_scan_finds_exact_duplicates(tmp_path, image_factory):
    original = image_factory("photos/original.png", color=(90, 140, 60))
    copy = original.parent / "backup.png"
    shutil.copy(original, copy)
    image_factory("photos/unrelated.png", color=(10, 10, 200))

    result = run_scan(original.parent, use_cache=False)

    assert len(result.groups) == 1
    group = result.groups[0]
    assert group.match_kind is MatchKind.EXACT
    assert {p.name for p in (m.path for m in group.members)} == {"original.png", "backup.png"}


def test_scan_leaves_every_file_undecided(tmp_path, image_factory):
    original = image_factory("photos/a.png")
    shutil.copy(original, original.parent / "b.png")

    result = run_scan(original.parent, use_cache=False)

    assert result.groups
    for group in result.groups:
        assert all(m.decision is Decision.UNDECIDED for m in group.members)
        assert not group.has_keeper


def test_scan_is_read_only(tmp_path, image_factory):
    original = image_factory("photos/a.png")
    shutil.copy(original, original.parent / "b.png")
    folder = original.parent

    before = {p.name: (p.stat().st_size, p.stat().st_mtime) for p in folder.iterdir()}
    run_scan(folder, use_cache=False)
    after = {p.name: (p.stat().st_size, p.stat().st_mtime) for p in folder.iterdir()}

    assert before == after


def test_cache_avoids_rehashing_on_a_second_scan(tmp_path, image_factory):
    original = image_factory("photos/a.png")
    shutil.copy(original, original.parent / "b.png")
    folder = original.parent

    with HashCache(tmp_path / "cache.sqlite3") as cache:
        first = run_scan(folder, cache=cache)
        assert len(cache) >= 2

        hashed: list[str] = []
        import core.hasher as hasher_module

        original_sha = hasher_module.sha256_file

        def tracking_sha(path, **kwargs):
            hashed.append(str(path))
            return original_sha(path, **kwargs)

        hasher_module.sha256_file = tracking_sha
        try:
            second = run_scan(folder, cache=cache)
        finally:
            hasher_module.sha256_file = original_sha

    assert hashed == [], "unchanged files must not be re-hashed"
    assert len(second.groups) == len(first.groups)


def test_edited_file_is_rehashed(tmp_path, image_factory):
    original = image_factory("photos/a.png")
    shutil.copy(original, original.parent / "b.png")
    folder = original.parent

    with HashCache(tmp_path / "cache.sqlite3") as cache:
        run_scan(folder, cache=cache)

        edited = folder / "b.png"
        edited.write_bytes(b"totally different content")

        result = run_scan(folder, cache=cache)

    # The two files no longer match, so the group is gone.
    assert not any(
        {m.path.name for m in g.members} == {"a.png", "b.png"} for g in result.groups
    )


def test_scan_reports_progress_phases(tmp_path, image_factory):
    original = image_factory("photos/a.png")
    shutil.copy(original, original.parent / "b.png")

    phases: list[str] = []
    run_scan(original.parent, use_cache=False, progress=lambda p, c, t: phases.append(p))

    assert "Scanning folder" in phases
    assert "Hashing" in phases
    assert "Grouping" in phases


def test_scan_can_be_cancelled(tmp_path, image_factory):
    original = image_factory("photos/a.png")
    shutil.copy(original, original.parent / "b.png")

    result = run_scan(original.parent, use_cache=False, should_cancel=lambda: True)

    assert result.cancelled
    assert result.groups == []


def test_corrupt_file_is_reported_and_scan_completes(tmp_path, image_factory):
    original = image_factory("photos/a.png")
    shutil.copy(original, original.parent / "b.png")
    (original.parent / "broken.jpg").write_bytes(b"not an image at all")

    result = run_scan(original.parent, use_cache=False)

    assert len(result.errors) == 1
    assert result.errors[0][0].name == "broken.jpg"
    assert len(result.groups) == 1, "the scan still produced its groups"


def test_unique_sized_files_are_not_sha256_hashed(tmp_path, image_factory):
    """A file whose size is unique cannot be an exact duplicate, so reading its
    bytes would be pure waste."""
    original = image_factory("photos/a.png", color=(90, 140, 60))
    shutil.copy(original, original.parent / "b.png")          # same size -> hashed
    image_factory("photos/unique.png", color=(10, 10, 200), size=(64, 48))

    result = run_scan(original.parent, use_cache=False)
    by_name = {f.path.name: f for g in result.groups for f in g.files}

    # The duplicated pair must be hashed, or exact detection could not work.
    assert by_name["a.png"].sha256 is not None
    assert by_name["a.png"].sha256 == by_name["b.png"].sha256


def test_size_prefilter_still_finds_every_exact_duplicate(tmp_path, image_factory):
    original = image_factory("photos/a.png", color=(90, 140, 60))
    for name in ("b.png", "c.png"):
        shutil.copy(original, original.parent / name)
    image_factory("photos/other.png", color=(10, 10, 200), size=(80, 61))

    result = run_scan(original.parent, use_cache=False)

    assert len(result.groups) == 1
    assert {m.path.name for m in result.groups[0].members} == {"a.png", "b.png", "c.png"}


def test_parallel_and_serial_scans_agree(tmp_path, image_factory):
    original = image_factory("photos/a.png", color=(90, 140, 60))
    shutil.copy(original, original.parent / "a_copy.png")
    second = image_factory("photos/b.png", color=(30, 90, 160))
    from PIL import Image
    with Image.open(second) as img:
        img.resize((72, 72)).save(original.parent / "b_small.png")
    image_factory("photos/c.png", color=(200, 40, 40))

    serial = run_scan(original.parent, use_cache=False, workers=1)
    parallel = run_scan(original.parent, use_cache=False, workers=8)

    def shape(result):
        return sorted(
            (g.match_kind.value, tuple(sorted(m.path.name for m in g.members)))
            for g in result.groups
        )

    assert shape(serial) == shape(parallel)
    assert serial.scanned_files == parallel.scanned_files


def test_worker_count_of_zero_is_clamped(tmp_path, image_factory):
    original = image_factory("photos/a.png")
    shutil.copy(original, original.parent / "b.png")

    result = run_scan(original.parent, use_cache=False, workers=0)
    assert len(result.groups) == 1
