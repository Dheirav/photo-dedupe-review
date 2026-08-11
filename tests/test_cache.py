from __future__ import annotations

from pathlib import Path

import pytest

from core.cache import HashCache
from core.models import MediaFile, MediaKind


@pytest.fixture
def cache(tmp_path):
    with HashCache(tmp_path / "cache.sqlite3") as store:
        yield store


def _media(path: str = "/a.jpg", *, size: int = 100, mtime: float = 1000.0) -> MediaFile:
    return MediaFile(path=Path(path), size=size, mtime=mtime, kind=MediaKind.IMAGE)


def test_miss_on_empty_cache(cache):
    assert not cache.get(_media())


def test_round_trip(cache):
    stored = _media()
    stored.sha256 = "abc"
    stored.phash = "0" * 16
    stored.dhash = "1" * 16
    stored.avg_color = (10, 20, 30)
    stored.width, stored.height = 640, 480
    cache.put(stored)

    loaded = _media()
    assert cache.get(loaded)
    assert loaded.sha256 == "abc"
    assert loaded.phash == "0" * 16
    assert loaded.avg_color == (10, 20, 30)
    assert (loaded.width, loaded.height) == (640, 480)


def test_changed_mtime_invalidates_the_entry(cache):
    stored = _media(mtime=1000.0)
    stored.sha256 = "abc"
    cache.put(stored)

    edited = _media(mtime=2000.0)
    assert not cache.get(edited)
    assert edited.sha256 is None


def test_changed_size_invalidates_the_entry(cache):
    stored = _media(size=100)
    stored.sha256 = "abc"
    cache.put(stored)

    assert not cache.get(_media(size=200))


def test_put_replaces_an_existing_row(cache):
    first = _media()
    first.sha256 = "old"
    cache.put(first)

    second = _media()
    second.sha256 = "new"
    cache.put(second)

    assert len(cache) == 1
    loaded = _media()
    cache.get(loaded)
    assert loaded.sha256 == "new"


def test_low_detail_flag_survives_the_round_trip(cache):
    stored = _media()
    stored.sha256 = "abc"
    stored.is_low_detail = True
    cache.put(stored)

    loaded = _media()
    cache.get(loaded)
    assert loaded.is_low_detail is True


def test_prune_missing_drops_vanished_files(tmp_path, cache):
    real = tmp_path / "real.jpg"
    real.write_bytes(b"x")

    present = MediaFile(path=real, size=1, mtime=real.stat().st_mtime, kind=MediaKind.IMAGE)
    present.sha256 = "a"
    cache.put(present)

    absent = _media("/definitely/not/here.jpg")
    absent.sha256 = "b"
    cache.put(absent)

    assert cache.prune_missing() == 1
    assert len(cache) == 1


def test_clear_empties_the_cache(cache):
    stored = _media()
    stored.sha256 = "abc"
    cache.put(stored)
    cache.clear()
    assert len(cache) == 0


def test_cache_persists_across_connections(tmp_path):
    path = tmp_path / "cache.sqlite3"
    with HashCache(path) as first:
        stored = _media()
        stored.sha256 = "persisted"
        first.put(stored)

    with HashCache(path) as second:
        loaded = _media()
        assert second.get(loaded)
        assert loaded.sha256 == "persisted"


def test_opens_a_database_created_by_an_older_version(tmp_path):
    """Regression: CREATE TABLE IF NOT EXISTS leaves an old table alone, so a
    cache file from a previous version used to fail every write."""
    import sqlite3

    path = tmp_path / "old.sqlite3"
    legacy = sqlite3.connect(str(path))
    legacy.execute(
        """
        CREATE TABLE file_hashes (
            path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime REAL NOT NULL,
            sha256 TEXT, phash TEXT, dhash TEXT
        )
        """
    )
    legacy.execute(
        "INSERT INTO file_hashes (path, size, mtime, sha256) VALUES (?, ?, ?, ?)",
        ("/a.jpg", 100, 1000.0, "stale"),
    )
    legacy.commit()
    legacy.close()

    with HashCache(path) as cache:
        stored = _media()
        stored.sha256 = "fresh"
        cache.put(stored)          # must not raise

        loaded = _media()
        assert cache.get(loaded)
        assert loaded.sha256 == "fresh"


def test_rows_from_an_older_hash_version_are_treated_as_stale(tmp_path):
    """Hashes computed by a different algorithm version must not be reused."""
    import core.hasher as hasher_module

    path = tmp_path / "c.sqlite3"
    with HashCache(path) as cache:
        stored = _media()
        stored.sha256 = "abc"
        stored.phash = "0" * 16
        cache.put(stored)
        assert cache.get(_media())

    with HashCache(path) as cache:
        cache._conn.execute("UPDATE file_hashes SET version = ?", (hasher_module.HASH_VERSION - 1,))
        cache._conn.commit()

        loaded = _media()
        assert not cache.get(loaded)
        assert loaded.phash is None


def test_put_many_writes_every_row(cache):
    files = []
    for index in range(25):
        media = _media(f"/f{index}.jpg")
        media.sha256 = f"h{index}"
        files.append(media)

    cache.put_many(files)

    assert len(cache) == 25
    loaded = _media("/f7.jpg")
    assert cache.get(loaded) and loaded.sha256 == "h7"


def test_prune_if_due_runs_once_then_throttles(tmp_path):
    """Pruning stats every row, so it must not run on every scan."""
    path = tmp_path / "c.sqlite3"
    with HashCache(path) as cache:
        gone = _media("/vanished.jpg")
        gone.sha256 = "x"
        cache.put(gone)

        assert cache.prune_if_due(now=1_000_000.0) == 1
        assert len(cache) == 0

        another = _media("/also-gone.jpg")
        another.sha256 = "y"
        cache.put(another)

        # Too soon -- the second call must be a no-op.
        assert cache.prune_if_due(now=1_000_100.0) == 0
        assert len(cache) == 1

        # A day later it runs again.
        assert cache.prune_if_due(now=1_000_000.0 + 86_401) == 1


def test_prune_keeps_files_that_still_exist(tmp_path):
    real = tmp_path / "real.jpg"
    real.write_bytes(b"x")

    with HashCache(tmp_path / "c.sqlite3") as cache:
        present = MediaFile(path=real, size=1, mtime=real.stat().st_mtime, kind=MediaKind.IMAGE)
        present.sha256 = "a"
        cache.put(present)

        assert cache.prune_if_due(now=1.0) == 0
        assert len(cache) == 1
