"""Ties scanner -> cache -> hasher -> video -> grouping into one scan.

Kept in ``core/`` rather than in the Qt worker so the whole pipeline can be
tested without a running QApplication.  The worker is then a thread wrapper and
nothing more.

Three things keep a large library fast:

* **The cache** skips any file whose ``(path, size, mtime)`` is unchanged.
* **A size pre-filter** means SHA-256 only runs on files whose size collides
  with another file.  A file with a unique size cannot be an exact duplicate of
  anything, so reading its bytes would be wasted I/O.
* **A thread pool** overlaps decode and disk I/O.  Pillow and hashlib both
  release the GIL around their heavy work, so threads genuinely parallelise
  here without the pickling cost of processes.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import hasher, scanner, video
from .cache import HashCache
from .grouping import build_groups
from .models import MediaFile, MediaKind, ScanResult

# Called with (phase_name, current, total).
ProgressFn = Callable[[str, int, int], None]
CancelFn = Callable[[], bool]


def default_workers() -> int:
    """Thread count for the hashing stages.

    Scanning is a mix of disk I/O and image decode, so a little oversubscription
    beats one-thread-per-core; the cap keeps memory sane on big-core machines.
    """
    return max(1, min(16, (os.cpu_count() or 4) + 4))


def _noop_progress(phase: str, current: int, total: int) -> None:
    pass


def _never_cancel() -> bool:
    return False


def _run_stage(
    items: list[MediaFile],
    work: Callable[[MediaFile], object],
    *,
    phase: str,
    workers: int,
    progress: ProgressFn,
    should_cancel: CancelFn,
) -> None:
    """Apply ``work`` to every item, in parallel, reporting progress.

    Cancellation is checked as results land; already-submitted tasks are allowed
    to finish (they are short) rather than being killed mid-file.
    """
    total = len(items)
    if not total:
        return
    progress(phase, 0, total)

    if workers <= 1:
        for done, media in enumerate(items, start=1):
            if should_cancel():
                return
            work(media)
            progress(phase, done, total)
        return

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(work, media): media for media in items}
        for done, future in enumerate(as_completed(futures), start=1):
            future.result()
            progress(phase, done, total)
            if should_cancel():
                for pending in futures:
                    pending.cancel()
                return


def run_scan(
    root: Path,
    *,
    cache: HashCache | None = None,
    use_cache: bool = True,
    workers: int | None = None,
    progress: ProgressFn | None = None,
    should_cancel: CancelFn | None = None,
) -> ScanResult:
    """Scan ``root`` and return grouped duplicates.

    Read-only throughout.  ``should_cancel`` is polled during every phase, so
    cancelling is prompt even on a large library.
    """
    progress = progress or _noop_progress
    should_cancel = should_cancel or _never_cancel
    workers = default_workers() if workers is None else max(1, workers)
    started = time.monotonic()
    root = Path(root)

    scanner.enable_heif_support()

    owns_cache = False
    if use_cache and cache is None:
        cache = HashCache()
        owns_cache = True

    try:
        progress("Scanning folder", 0, 0)
        files = scanner.scan_directory(
            root,
            progress=lambda count, path: progress("Scanning folder", count, 0),
            should_cancel=should_cancel,
        )

        result = ScanResult(root=root, scanned_files=len(files))

        if should_cancel():
            result.cancelled = True
            result.duration_seconds = time.monotonic() - started
            return result

        # Anything unchanged since the last scan keeps its stored hashes.
        fresh: list[MediaFile] = []
        for media in files:
            if cache is not None and cache.get(media):
                continue
            fresh.append(media)

        # A file whose size is unique in this scan cannot be an exact duplicate,
        # so its bytes never need reading.  Sizes come from every file, cached
        # ones included, or a new file could be wrongly judged unique.
        size_counts = Counter(f.size for f in files if f.error is None)
        needs_sha = [
            f for f in fresh
            if f.error is None and f.sha256 is None and size_counts[f.size] > 1
        ]
        needs_perceptual = [f for f in fresh if f.kind is MediaKind.IMAGE and f.error is None]
        needs_video = [f for f in fresh if f.kind is MediaKind.VIDEO and f.error is None]

        _run_stage(
            needs_sha, hasher.compute_sha,
            phase="Hashing", workers=workers,
            progress=progress, should_cancel=should_cancel,
        )
        _run_stage(
            needs_perceptual, hasher.compute_perceptual,
            phase="Reading images", workers=workers,
            progress=progress, should_cancel=should_cancel,
        )
        _run_stage(
            needs_video, video.analyze_video,
            phase="Reading videos", workers=workers,
            progress=progress, should_cancel=should_cancel,
        )

        if cache is not None:
            cache.put_many([f for f in fresh if f.error is None])
            try:
                cache.prune_if_due(now=time.time())
            except Exception:
                pass  # A cache we cannot tidy is not a reason to fail a scan.

        result.errors = [(f.path, f.error) for f in files if f.error]
        result.skipped_files = len(result.errors)

        if should_cancel():
            result.cancelled = True
            result.duration_seconds = time.monotonic() - started
            return result

        progress("Grouping", 0, 0)
        result.groups = build_groups(files, should_cancel=should_cancel)
        result.cancelled = should_cancel()
        result.duration_seconds = time.monotonic() - started
        return result
    finally:
        if owns_cache and cache is not None:
            cache.close()
