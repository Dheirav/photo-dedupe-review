"""SQLite hash cache keyed on ``(path, size, mtime)``.

Re-scanning a photo library should not re-hash a hundred thousand unchanged
files.  If size *or* mtime differs from the cached row the entry is treated as
a miss, so an edited file is never served a stale hash.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .hasher import HASH_VERSION
from .models import MediaFile

DEFAULT_CACHE_DIR = Path.home() / ".media_dup_review"
DEFAULT_CACHE_PATH = DEFAULT_CACHE_DIR / "hash_cache.sqlite3"

# Pruning stats every row, so it is throttled rather than run per scan.
PRUNE_INTERVAL_SECONDS = 24 * 60 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS file_hashes (
    path        TEXT PRIMARY KEY,
    size        INTEGER NOT NULL,
    mtime       REAL NOT NULL,
    sha256      TEXT,
    phash       TEXT,
    dhash       TEXT,
    avg_r       INTEGER,
    avg_g       INTEGER,
    avg_b       INTEGER,
    low_detail  INTEGER NOT NULL DEFAULT 0,
    width       INTEGER,
    height      INTEGER,
    duration    REAL,
    version     INTEGER NOT NULL DEFAULT 0
);
"""

# Columns that may be missing from a database created by an earlier version.
# ALTER TABLE ADD COLUMN requires a non-constant-free default, hence the plain
# defaults here.
COLUMNS = [
    ("sha256", "TEXT"),
    ("phash", "TEXT"),
    ("dhash", "TEXT"),
    ("avg_r", "INTEGER"),
    ("avg_g", "INTEGER"),
    ("avg_b", "INTEGER"),
    ("low_detail", "INTEGER NOT NULL DEFAULT 0"),
    ("width", "INTEGER"),
    ("height", "INTEGER"),
    ("duration", "REAL"),
    ("version", "INTEGER NOT NULL DEFAULT 0"),
]


class HashCache:
    """A tiny persistent hash store.  Usable as a context manager."""

    def __init__(self, path: Path | str | None = None) -> None:
        # Resolved here rather than as a default argument so tests (and callers
        # wanting a private cache) can point DEFAULT_CACHE_PATH elsewhere.
        self.path = Path(path) if path is not None else Path(DEFAULT_CACHE_PATH)
        if self.path.parent and str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after this database was first created.

        ``CREATE TABLE IF NOT EXISTS`` silently leaves an older table alone, so
        without this an upgraded install fails every write against a cache file
        from a previous version.  The cache is disposable, so a column added
        here simply starts out at its default and the affected rows are treated
        as stale.
        """
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(file_hashes)")
        }
        for column, definition in COLUMNS:
            if column not in existing:
                self._conn.execute(
                    f"ALTER TABLE file_hashes ADD COLUMN {column} {definition}"
                )

    def __enter__(self) -> HashCache:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    def get(self, media: MediaFile) -> bool:
        """Populate ``media`` from cache.  Returns True on a hit.

        A row whose size or mtime no longer matches counts as a miss.
        """
        row = self._conn.execute(
            "SELECT * FROM file_hashes WHERE path = ?", (str(media.path),)
        ).fetchone()
        if row is None:
            return False
        if row["size"] != media.size or row["mtime"] != media.mtime:
            return False
        if row["version"] != HASH_VERSION:
            # Written by a version whose hashes are not comparable with ours.
            return False

        media.sha256 = row["sha256"]
        media.phash = row["phash"]
        media.dhash = row["dhash"]
        media.is_low_detail = bool(row["low_detail"])
        if row["avg_r"] is not None:
            media.avg_color = (row["avg_r"], row["avg_g"], row["avg_b"])
        if row["width"] is not None:
            media.width = row["width"]
        if row["height"] is not None:
            media.height = row["height"]
        if row["duration"] is not None:
            media.duration = row["duration"]
        return True

    def put(self, media: MediaFile) -> None:
        """Insert or replace the cached row for ``media``."""
        avg = media.avg_color or (None, None, None)
        self._conn.execute(
            """
            INSERT INTO file_hashes
                (path, size, mtime, sha256, phash, dhash,
                 avg_r, avg_g, avg_b, low_detail, width, height, duration, version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                size=excluded.size, mtime=excluded.mtime, sha256=excluded.sha256,
                phash=excluded.phash, dhash=excluded.dhash,
                avg_r=excluded.avg_r, avg_g=excluded.avg_g, avg_b=excluded.avg_b,
                low_detail=excluded.low_detail, width=excluded.width,
                height=excluded.height, duration=excluded.duration,
                version=excluded.version
            """,
            (
                str(media.path), media.size, media.mtime, media.sha256,
                media.phash, media.dhash, avg[0], avg[1], avg[2],
                int(media.is_low_detail), media.width, media.height, media.duration,
                HASH_VERSION,
            ),
        )
        self._conn.commit()

    def put_many(self, files: list[MediaFile]) -> None:
        """Write a batch in one transaction.

        :meth:`put` commits per row, which means one fsync per file -- fine for
        a handful, ruinous for the tens of thousands a real library produces.
        """
        rows = []
        for media in files:
            avg = media.avg_color or (None, None, None)
            rows.append((
                str(media.path), media.size, media.mtime, media.sha256,
                media.phash, media.dhash, avg[0], avg[1], avg[2],
                int(media.is_low_detail), media.width, media.height,
                media.duration, HASH_VERSION,
            ))
        if not rows:
            return
        self._conn.executemany(
            """
            INSERT INTO file_hashes
                (path, size, mtime, sha256, phash, dhash,
                 avg_r, avg_g, avg_b, low_detail, width, height, duration, version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                size=excluded.size, mtime=excluded.mtime, sha256=excluded.sha256,
                phash=excluded.phash, dhash=excluded.dhash,
                avg_r=excluded.avg_r, avg_g=excluded.avg_g, avg_b=excluded.avg_b,
                low_detail=excluded.low_detail, width=excluded.width,
                height=excluded.height, duration=excluded.duration,
                version=excluded.version
            """,
            rows,
        )
        self._conn.commit()

    def _meta_get(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM cache_meta WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def _meta_set(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO cache_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def prune_if_due(self, *, now: float, interval: float = PRUNE_INTERVAL_SECONDS) -> int:
        """Prune vanished files, at most once per ``interval``.

        Without this the cache only ever grows: a library that is reorganised
        or moved leaves a row per file forever.  Pruning stats every row, so
        running it on every scan would undo the point of having a cache.
        """
        last = self._meta_get("last_prune")
        if last is not None:
            try:
                if now - float(last) < interval:
                    return 0
            except ValueError:
                pass
        removed = self.prune_missing()
        self._meta_set("last_prune", str(now))
        return removed

    def prune_missing(self) -> int:
        """Drop rows whose file no longer exists.  Returns the number removed."""
        rows = self._conn.execute("SELECT path FROM file_hashes").fetchall()
        gone = [(row["path"],) for row in rows if not Path(row["path"]).exists()]
        if gone:
            self._conn.executemany("DELETE FROM file_hashes WHERE path = ?", gone)
            self._conn.commit()
        return len(gone)

    def clear(self) -> None:
        self._conn.execute("DELETE FROM file_hashes")
        self._conn.commit()

    def __len__(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM file_hashes").fetchone()[0]
