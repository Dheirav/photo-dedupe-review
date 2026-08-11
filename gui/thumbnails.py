"""Off-thread thumbnail loading with an on-disk cache.

Decoding a full-size photo takes long enough to be felt, and doing it in a
widget constructor means the UI freezes on every group change -- precisely when
the user is moving fastest.  Here the decode happens on a ``QThreadPool`` and
the result arrives by signal.

``QPixmap`` may only be touched on the GUI thread, so workers produce a
``QImage`` (which is safe to build anywhere) and the conversion happens in the
receiving slot.

Decoded thumbnails are also cached on disk, keyed on ``(path, size, mtime)``,
so a second pass over the same library is near-instant and a re-scan does not
redo the work.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap

from core.models import MediaKind

THUMBNAIL_CACHE_DIR = Path.home() / ".media_dup_review" / "thumbnails"
# Upper bound for the on-disk thumbnail cache. At ~12 KB per thumbnail this is
# roughly 40k images -- large enough to stay useful, bounded enough that it
# cannot quietly eat a disk.
MAX_CACHE_BYTES = 500 * 1024 * 1024
THUMBNAIL_SIZE = 220
# Stored a little larger than displayed so the cache survives modest UI changes.
CACHE_EDGE = 320


def cache_key(path: Path, size: int, mtime: float) -> str:
    """Identity of one thumbnail: content-dependent, so edits invalidate it."""
    raw = f"{path}|{size}|{mtime}|{CACHE_EDGE}|v2-oriented".encode("utf-8", "replace")
    return hashlib.sha256(raw).hexdigest()


def cached_path(key: str, *, directory: Path | None = None) -> Path:
    directory = Path(directory) if directory is not None else THUMBNAIL_CACHE_DIR
    # Shard by first two hex chars: one flat directory of 100k files is slow to
    # enumerate on Windows.
    return directory / key[:2] / f"{key}.jpg"


def _decode(path: Path, kind: MediaKind) -> QImage | None:
    """Produce a thumbnail QImage, or ``None`` when nothing can be rendered."""
    if kind is MediaKind.VIDEO:
        return _decode_video(path)

    # Qt first: it is fast and handles the common formats natively.
    reader = QImageReader(str(path))
    # Without this a phone photo renders sideways -- Qt ignores EXIF
    # orientation by default, unlike every image viewer the user knows.
    reader.setAutoTransform(True)
    image = reader.read()
    if not image.isNull():
        return image.scaled(
            CACHE_EDGE, CACHE_EDGE, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
    return _decode_via_pillow(path)


def _decode_via_pillow(path: Path) -> QImage | None:
    """Fallback for formats Qt cannot read natively (HEIC, some TIFFs)."""
    try:
        from PIL import Image, ImageOps
        from PIL.ImageQt import ImageQt
    except ImportError:
        return None
    try:
        with Image.open(path) as img:
            try:
                img.draft("RGB", (CACHE_EDGE, CACHE_EDGE))
            except Exception:
                pass
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            img = img.convert("RGB")
            img.thumbnail((CACHE_EDGE, CACHE_EDGE))
            # Copy: ImageQt keeps a reference to the PIL buffer, which dies with
            # the `with` block.
            return QImage(ImageQt(img)).copy()
    except Exception:
        return None


def _decode_video(path: Path) -> QImage | None:
    from core.video import extract_middle_frame

    frame = extract_middle_frame(path)
    if frame is None:
        return None
    try:
        from PIL.ImageQt import ImageQt

        frame.thumbnail((CACHE_EDGE, CACHE_EDGE))
        return QImage(ImageQt(frame)).copy()
    except Exception:
        return None


def prune_cache(
    *,
    directory: Path | None = None,
    max_bytes: int = MAX_CACHE_BYTES,
) -> int:
    """Trim the thumbnail cache to ``max_bytes``, dropping least-recent first.

    Returns the number of files removed.  Thumbnails are pure derived data, so
    deleting them costs only the time to regenerate.
    """
    directory = Path(directory) if directory is not None else THUMBNAIL_CACHE_DIR
    if not directory.exists():
        return 0

    entries = []
    total = 0
    for path in directory.rglob("*.jpg"):
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append((stat.st_mtime, stat.st_size, path))
        total += stat.st_size

    if total <= max_bytes:
        return 0

    entries.sort()   # oldest first
    removed = 0
    for _mtime, size, path in entries:
        if total <= max_bytes:
            break
        try:
            path.unlink()
        except OSError:
            continue
        total -= size
        removed += 1
    return removed


class _Signals(QObject):
    # QRunnable is not a QObject, so signals live on a helper.
    done = Signal(str, object)   # request token, QImage or None


class _ThumbnailJob(QRunnable):
    """Loads one thumbnail: disk cache first, then a real decode."""

    def __init__(self, token: str, path: Path, kind: MediaKind, key: str, directory: Path) -> None:
        super().__init__()
        self.signals = _Signals()
        self.token = token
        self.path = path
        self.kind = kind
        self.key = key
        self.directory = directory

    def run(self) -> None:  # noqa: D102 - QRunnable entry point
        try:
            image = self._from_cache()
            if image is None:
                image = _decode(self.path, self.kind)
                if image is not None:
                    self._to_cache(image)
        except Exception:
            image = None
        self.signals.done.emit(self.token, image)

    def _from_cache(self) -> QImage | None:
        target = cached_path(self.key, directory=self.directory)
        if not target.exists():
            return None
        image = QImage(str(target))
        return None if image.isNull() else image

    def _to_cache(self, image: QImage) -> None:
        target = cached_path(self.key, directory=self.directory)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            image.save(str(target), "JPEG", 85)
        except Exception:
            pass  # A cache that cannot be written is not an error worth raising.


class ThumbnailLoader(QObject):
    """Queues thumbnail requests and emits results as they arrive.

    Requests are keyed by a caller-supplied token so a widget can ignore a
    result that lands after the user has already moved on.
    """

    ready = Signal(str, QPixmap)   # token, pixmap

    def __init__(self, *, directory: Path | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.directory = Path(directory) if directory is not None else THUMBNAIL_CACHE_DIR
        self._pool = QThreadPool(self)
        # Leave headroom so thumbnail work never starves the UI thread.
        self._pool.setMaxThreadCount(max(2, (QThreadPool.globalInstance().maxThreadCount() or 4) - 1))
        self._live: set[str] = set()

    def request(self, token: str, path: Path, kind: MediaKind, size: int, mtime: float) -> None:
        """Queue a thumbnail load; :attr:`ready` fires with ``token`` when done."""
        self._live.add(token)
        job = _ThumbnailJob(token, Path(path), kind, cache_key(Path(path), size, mtime), self.directory)
        job.signals.done.connect(self._on_done)
        self._pool.start(job)

    def cancel(self, token: str) -> None:
        """Stop caring about ``token``.  A result already in flight is dropped."""
        self._live.discard(token)

    def cancel_all(self) -> None:
        self._live.clear()

    def wait(self, timeout_ms: int = 5000) -> bool:
        """Block until queued jobs finish -- used on shutdown and by tests."""
        return self._pool.waitForDone(timeout_ms)

    def _on_done(self, token: str, image) -> None:
        # Runs on the GUI thread (queued connection), so QPixmap is safe here.
        if token not in self._live:
            return
        self._live.discard(token)
        if image is None or image.isNull():
            return
        self.ready.emit(token, QPixmap.fromImage(image))
