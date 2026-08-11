"""Hashing: SHA-256 for exact matches, pHash/dHash for perceptual matches.

Low-detail images (solid colours, blank scans) are the known false-positive
source for perceptual hashing -- every blank page hashes to roughly the same
value.  A cheap average-colour/detail gate runs first: files below a detail
threshold are flagged ``is_low_detail`` and skipped by the perceptual stage
entirely, which both avoids the false positives and saves the pHash work.
Those files still participate in exact SHA-256 matching.

Performance notes: every perceptual property is derived from a *single* decode
of each image (:func:`compute_perceptual`), and JPEGs are decoded at reduced
scale via ``Image.draft`` since the hashes only ever look at a 32x32 thumbnail.
Because that changes the pixels the hashes see, :data:`HASH_VERSION` is stored
alongside cached hashes so rows written by an older version are recomputed
rather than silently mixed with new ones.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

from .models import MediaFile, MediaKind

CHUNK_SIZE = 1 << 20  # 1 MiB

# Bump whenever a change here would produce different hash values for the same
# file, so core.cache can invalidate rows written by an older version.
# 3: hashes are taken after applying EXIF orientation.
HASH_VERSION = 3

# Standard deviation across a downscaled greyscale thumbnail, below which we
# consider the image too flat for perceptual hashing to mean anything.
LOW_DETAIL_STD_THRESHOLD = 6.0
DETAIL_PROBE_SIZE = (32, 32)

# Lower bound for the reduced-scale JPEG decode.  Comfortably above the 32x32
# the hashes actually consume, so the extra detail is thrown away anyway.
DRAFT_SIZE = (512, 512)


def sha256_file(path: Path, *, chunk_size: int = CHUNK_SIZE) -> str:
    """Stream a file through SHA-256 so huge videos do not blow up memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_for_hashing(path: Path):
    """Decode an image once, upright, at reduced scale where the format allows.

    EXIF orientation is applied first.  A phone photo and a copy that has been
    physically rotated to match are the same picture, but their pixel buffers
    are transposed, so without this they hash completely differently and are
    never grouped.
    """
    from PIL import Image, ImageOps

    with Image.open(path) as img:
        # No-op for formats that cannot be decoded at scale (PNG, BMP, ...).
        try:
            img.draft("RGB", DRAFT_SIZE)
        except Exception:
            pass
        try:
            img = ImageOps.exif_transpose(img)
        except Exception:
            pass  # No/!broken EXIF -- the untransposed image is still usable.
        return img.convert("RGB")


def _avg_and_detail(rgb) -> tuple[tuple[int, int, int], float]:
    """Mean RGB and greyscale standard deviation, from one shared thumbnail."""
    small = rgb.resize(DETAIL_PROBE_SIZE)
    pixels = list(small.getdata())
    count = len(pixels)
    avg = (
        sum(p[0] for p in pixels) // count,
        sum(p[1] for p in pixels) // count,
        sum(p[2] for p in pixels) // count,
    )

    grey = list(small.convert("L").getdata())
    mean = sum(grey) / count
    variance = sum((v - mean) ** 2 for v in grey) / count
    return avg, variance ** 0.5


def compute_avg_color(path: Path) -> tuple[int, int, int] | None:
    """Mean RGB of the image, or ``None`` if it cannot be read."""
    try:
        rgb = _load_for_hashing(path)
    except Exception:
        return None
    try:
        return _avg_and_detail(rgb)[0]
    except Exception:
        return None


def detail_score(path: Path) -> float | None:
    """Greyscale standard deviation of a small thumbnail.

    A flat colour field scores ~0; a photograph scores tens.  Returns ``None``
    when the image cannot be opened.
    """
    try:
        rgb = _load_for_hashing(path)
    except Exception:
        return None
    try:
        return _avg_and_detail(rgb)[1]
    except Exception:
        return None


def is_low_detail(path: Path, *, threshold: float = LOW_DETAIL_STD_THRESHOLD) -> bool:
    """Whether this image is too flat for perceptual hashing to be meaningful."""
    score = detail_score(path)
    if score is None:
        return False
    return score < threshold


def perceptual_hashes(path: Path) -> tuple[str | None, str | None]:
    """Return ``(phash, dhash)`` as hex strings, or ``(None, None)`` on failure."""
    try:
        import imagehash
    except ImportError:
        return (None, None)
    try:
        rgb = _load_for_hashing(path)
        return (str(imagehash.phash(rgb)), str(imagehash.dhash(rgb)))
    except Exception:
        return (None, None)


# Edge length of the greyscale thumbnail used to confirm a hash match against
# actual pixels.  Small enough to be cheap, large enough to separate the two
# cases: pose and framing changes survive this downsampling, whereas
# re-compression artefacts do not.
PIXEL_SIGNATURE_SIZE = 32


@lru_cache(maxsize=8192)
def _cached_signature(path_str: str, size: int, mtime: float) -> tuple[int, ...] | None:
    try:
        rgb = _load_for_hashing(Path(path_str))
        small = rgb.convert("L").resize((size, size))
        return tuple(small.getdata())
    except Exception:
        return None


def pixel_signature(path: Path, *, size: int = PIXEL_SIGNATURE_SIZE) -> tuple[int, ...] | None:
    """A small greyscale thumbnail used to confirm a perceptual match.

    Perceptual hashes describe overall structure, so two different photos of the
    same scene -- the burst shots any phone library is full of -- can land within
    the hash threshold.  Comparing actual pixels at this size settles it.

    Only ever computed for pairs that already passed the hash test, so the cost
    is a couple of decodes per candidate rather than per file.  ``mtime`` is part
    of the memo key so an edited file is not served a stale signature.
    """
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    return _cached_signature(str(path), size, mtime)


def compute_sha(media: MediaFile) -> MediaFile:
    """Fill in ``media.sha256``, recording rather than raising on failure."""
    try:
        media.sha256 = sha256_file(media.path)
    except OSError as exc:
        media.error = f"unreadable: {exc}"
    return media


def compute_perceptual(media: MediaFile) -> MediaFile:
    """Fill avg colour, the low-detail flag and (unless flat) pHash/dHash.

    One decode feeds all of them.
    """
    if media.kind is not MediaKind.IMAGE:
        return media

    try:
        import imagehash
    except ImportError:
        return media

    try:
        rgb = _load_for_hashing(media.path)
    except Exception as exc:
        if media.error is None:
            media.error = f"unreadable image: {exc}"
        return media

    try:
        media.avg_color, score = _avg_and_detail(rgb)
        media.is_low_detail = score < LOW_DETAIL_STD_THRESHOLD
        if media.is_low_detail:
            # Flat images skip the expensive hashes entirely.
            return media
        media.phash = str(imagehash.phash(rgb))
        media.dhash = str(imagehash.dhash(rgb))
    except Exception:
        # A partially decodable image still keeps whatever we managed to read.
        pass
    return media


def hash_file(media: MediaFile, *, perceptual: bool = True) -> MediaFile:
    """Fill in every hash field on ``media`` in place, and return it.

    Errors are recorded on ``media.error`` rather than raised: a single bad
    file must not take down the scan.
    """
    compute_sha(media)
    if media.error is not None:
        return media
    if perceptual:
        compute_perceptual(media)
    return media


def hash_all(
    files: list[MediaFile],
    *,
    perceptual: bool = True,
    progress=None,
    should_cancel=None,
) -> list[MediaFile]:
    """Hash a batch of files, polling ``should_cancel`` between each one."""
    for index, media in enumerate(files, start=1):
        if should_cancel is not None and should_cancel():
            break
        hash_file(media, perceptual=perceptual)
        if progress is not None:
            progress(index, media.path)
    return files
