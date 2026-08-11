"""Video handling: duration probing and representative-frame hashing.

Two videos are only ever compared when their durations match within
``DURATION_TOLERANCE``; a five-second clip and a two-hour film whose middle
frames happen to both be dark are not duplicates.  OpenCV is imported lazily so
the rest of ``core/`` works without it installed.
"""

from __future__ import annotations

from pathlib import Path

from .models import MediaFile, MediaKind

# Fractional duration difference two videos may have and still be compared.
DURATION_TOLERANCE = 0.05


def _open_capture(path: Path):
    import cv2

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        capture.release()
        return None
    return capture


def probe_duration(path: Path) -> float | None:
    """Duration in seconds, or ``None`` when the file cannot be probed."""
    try:
        import cv2
    except ImportError:
        return None

    capture = _open_capture(path)
    if capture is None:
        return None
    try:
        fps = capture.get(cv2.CAP_PROP_FPS)
        frames = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        if not fps or fps <= 0 or not frames or frames <= 0:
            return None
        return float(frames) / float(fps)
    finally:
        capture.release()


def extract_middle_frame(path: Path):
    """Return the middle frame as a PIL image, or ``None`` if unavailable.

    The middle frame is a reasonable representative: it dodges both the black
    lead-in frames and the credits/fade-out that many clips end on.
    """
    try:
        import cv2
        from PIL import Image
    except ImportError:
        return None

    capture = _open_capture(path)
    if capture is None:
        return None
    try:
        frames = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        if frames and frames > 0:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(frames // 2))
        ok, frame = capture.read()
        if not ok or frame is None:
            return None
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    except Exception:
        return None
    finally:
        capture.release()


def frame_hashes(path: Path) -> tuple[str | None, str | None]:
    """``(phash, dhash)`` of the representative frame."""
    try:
        import imagehash
    except ImportError:
        return (None, None)

    frame = extract_middle_frame(path)
    if frame is None:
        return (None, None)
    try:
        return (str(imagehash.phash(frame)), str(imagehash.dhash(frame)))
    except Exception:
        return (None, None)


def durations_match(a: float | None, b: float | None, *, tolerance: float = DURATION_TOLERANCE) -> bool:
    """Whether two durations are within ``tolerance`` of each other (relative)."""
    if a is None or b is None:
        return False
    if a <= 0 or b <= 0:
        return False
    longer = max(a, b)
    return abs(a - b) / longer <= tolerance


def analyze_video(media: MediaFile) -> MediaFile:
    """Fill duration + frame hashes on a video ``MediaFile``, in place.

    Opens the file once for both, rather than paying the container-parse cost
    twice via ``probe_duration`` and ``frame_hashes``.
    """
    if media.kind is not MediaKind.VIDEO:
        return media

    try:
        import cv2
        import imagehash
        from PIL import Image
    except ImportError:
        return media

    capture = _open_capture(media.path)
    if capture is None:
        return media
    try:
        fps = capture.get(cv2.CAP_PROP_FPS)
        frames = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        if fps and fps > 0 and frames and frames > 0:
            media.duration = float(frames) / float(fps)
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(frames // 2))

        ok, frame = capture.read()
        if ok and frame is not None:
            image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            media.phash = str(imagehash.phash(image))
            media.dhash = str(imagehash.dhash(image))
    except Exception:
        pass
    finally:
        capture.release()
    return media


def analyze_all(files: list[MediaFile], *, progress=None, should_cancel=None) -> list[MediaFile]:
    videos = [f for f in files if f.kind is MediaKind.VIDEO]
    for index, media in enumerate(videos, start=1):
        if should_cancel is not None and should_cancel():
            break
        analyze_video(media)
        if progress is not None:
            progress(index, media.path)
    return files
