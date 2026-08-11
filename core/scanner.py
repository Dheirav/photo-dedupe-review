"""Recursive, strictly read-only directory walk.

The scanner never opens a file for writing and never deletes anything.  A file
that cannot be read is recorded on the ``MediaFile.error`` field and the walk
carries on -- a corrupt JPEG in the middle of a photo library must not abort a
half-hour scan.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

from .models import MediaFile, MediaKind

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg",
}

# Directories that are never interesting and are expensive to walk.
SKIPPED_DIR_NAMES = {
    ".git", ".svn", ".hg", "__pycache__", "node_modules", ".venv", "venv",
    "$RECYCLE.BIN", "System Volume Information",
}


def classify(path: Path) -> MediaKind:
    """Map a file extension onto a :class:`MediaKind`."""
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return MediaKind.IMAGE
    if suffix in VIDEO_EXTENSIONS:
        return MediaKind.VIDEO
    return MediaKind.OTHER


def iter_files(root: Path, *, follow_symlinks: bool = False) -> Iterator[Path]:
    """Yield every regular file under ``root``.

    Symlinks are skipped by default so a self-referential link cannot send the
    walk into an infinite loop, and so the same file is not reported twice.
    """
    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
        dirnames[:] = [d for d in dirnames if d not in SKIPPED_DIR_NAMES and not d.startswith(".")]
        for filename in filenames:
            candidate = Path(dirpath) / filename
            if not follow_symlinks and candidate.is_symlink():
                continue
            yield candidate


def read_exif(path: Path) -> dict:
    """Best-effort EXIF read.  Returns ``{}`` for anything that is not a photo."""
    try:
        from PIL import ExifTags, Image
    except ImportError:  # Pillow is optional for the pure-metadata path.
        return {}

    try:
        with Image.open(path) as img:
            raw = img.getexif()
            if not raw:
                return {}
            return {
                ExifTags.TAGS.get(tag, str(tag)): value
                for tag, value in raw.items()
                if isinstance(value, (str, int, float))
            }
    except Exception:
        # Unreadable EXIF is not an error worth surfacing -- the file itself may
        # still be perfectly usable for hashing.
        return {}


def scan_directory(
    root: Path,
    *,
    include_other: bool = False,
    read_exif_data: bool = True,
    progress: Callable[[int, Path], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[MediaFile]:
    """Walk ``root`` and return a :class:`MediaFile` per media file found.

    ``progress`` is called with ``(count_so_far, path)`` and ``should_cancel``
    is polled between files so the GUI can stop a long scan promptly.
    """
    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(f"Not a directory: {root}")

    results: list[MediaFile] = []
    for index, path in enumerate(iter_files(root), start=1):
        if should_cancel is not None and should_cancel():
            break

        kind = classify(path)
        if kind is MediaKind.OTHER and not include_other:
            continue

        try:
            stat = path.stat()
        except OSError as exc:
            results.append(
                MediaFile(path=path, size=0, mtime=0.0, kind=kind, error=str(exc))
            )
            continue

        media = MediaFile(
            path=path,
            size=stat.st_size,
            mtime=stat.st_mtime,
            created_ts=getattr(stat, "st_birthtime", stat.st_ctime),
            kind=kind,
        )

        if kind is MediaKind.IMAGE:
            _fill_image_metadata(media, read_exif_data=read_exif_data)
        elif kind is MediaKind.VIDEO:
            _fill_video_metadata(media)

        results.append(media)
        if progress is not None:
            progress(index, path)

    return results


def _fill_image_metadata(media: MediaFile, *, read_exif_data: bool) -> None:
    """Populate width/height/EXIF, recording rather than raising on failure."""
    try:
        from PIL import Image
    except ImportError:
        return

    try:
        with Image.open(media.path) as img:
            media.width, media.height = img.size
    except Exception as exc:
        media.error = f"unreadable image: {exc}"
        return

    if read_exif_data:
        media.exif = read_exif(media.path)


def _fill_video_metadata(media: MediaFile) -> None:
    """Best-effort dimensions and duration for a video.

    Without this a video has no resolution, so the keep-recommendation cannot
    tell a 4K original from a downscaled copy.  Cheap: reads the container
    header, not the frames.
    """
    try:
        import cv2
    except ImportError:
        return

    capture = cv2.VideoCapture(str(media.path))
    if not capture.isOpened():
        capture.release()
        media.error = "could not open video stream"
        return
    try:
        media.width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)) or None
        media.height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)) or None
        fps = capture.get(cv2.CAP_PROP_FPS) or 0
        frames = capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        if fps > 0 and frames > 0:
            media.duration = float(frames) / float(fps)
    except Exception as exc:
        media.error = f"unreadable video: {exc}"
    finally:
        capture.release()


def enable_heif_support() -> bool:
    """Register the HEIC/HEIF opener when ``pillow-heif`` happens to be installed.

    Returns whether support is available, so the UI can say so honestly instead
    of silently producing empty groups for an iPhone library.
    """
    try:
        import pillow_heif  # type: ignore
    except ImportError:
        return False
    try:
        pillow_heif.register_heif_opener()
    except Exception:
        return False
    return True
