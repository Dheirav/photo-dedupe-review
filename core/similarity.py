"""Scoring functions and the thresholds that decide "similar enough".

Everything here is pure arithmetic on hash strings, so the thresholds can be
tuned and tested without touching a real image.
"""

from __future__ import annotations

from .models import MediaFile, MatchKind, MediaKind
from .video import durations_match

# Maximum Hamming distance (over 64-bit hashes) still considered a match.
PHASH_THRESHOLD = 8
DHASH_THRESHOLD = 10
VIDEO_FRAME_THRESHOLD = 6

# Two flat images whose mean colours differ by more than this are not similar,
# regardless of what their perceptual hashes say.
AVG_COLOR_TOLERANCE = 12

# Low-detail images carry no usable perceptual hash, so they are compared on
# mean colour instead of being excluded from matching altogether: two scans of
# the same blank page are duplicates even though pHash cannot tell.
LOW_DETAIL_COLOR_TOLERANCE = 25.0

# Cosine similarity above which two embeddings would count as a match.  Unused
# today -- no embedding model ships with this app (see README).
EMBEDDING_THRESHOLD = 0.92

# Maximum RMS difference between two 32x32 greyscale thumbnails for a
# hash-matched pair to be accepted as a real duplicate.  Sits in the gap
# between the two populations: re-encoded copies of one photo score around 1,
# while different shots of the same scene start around 4.5.
PIXEL_RMS_THRESHOLD = 3.5


def hex_to_bits(value: str) -> int:
    """Parse an ``imagehash`` hex string into an integer."""
    return int(value, 16)


def hamming_distance(a: str, b: str) -> int:
    """Bit difference between two hex hash strings of equal width."""
    if len(a) != len(b):
        raise ValueError(f"hash length mismatch: {len(a)} vs {len(b)}")
    return bin(hex_to_bits(a) ^ hex_to_bits(b)).count("1")


def hash_similarity(a: str, b: str) -> float:
    """Map a Hamming distance onto 0.0-1.0, where 1.0 is identical."""
    bits = max(len(a), len(b)) * 4
    if bits == 0:
        return 0.0
    return 1.0 - (hamming_distance(a, b) / bits)


def threshold_confidence(distance: float, threshold: float) -> float:
    """Confidence scaled against the threshold rather than the full hash width.

    Dividing by 64 bits makes everything look confident -- a match sitting
    exactly on an 8-bit threshold scores 0.875, which reads as near-certain
    when it is in fact marginal.  Scaling by ``threshold * 2`` puts a
    borderline match at 0.5 and a perfect one at 1.0, so sorting by confidence
    surfaces the pairs actually worth a second look.
    """
    if threshold <= 0:
        return 1.0 if distance == 0 else 0.0
    return max(0.0, 1.0 - (distance / (threshold * 2)))


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Standard cosine similarity; returns 0.0 for a zero-length vector."""
    if len(a) != len(b):
        raise ValueError(f"embedding length mismatch: {len(a)} vs {len(b)}")
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def is_exact_duplicate(a: MediaFile, b: MediaFile) -> bool:
    """Byte-identical, per SHA-256."""
    if a.sha256 is None or b.sha256 is None:
        return False
    return a.sha256 == b.sha256


def _avg_colors_close(a: MediaFile, b: MediaFile) -> bool:
    if a.avg_color is None or b.avg_color is None:
        return True  # No colour data -- do not use this gate to reject.
    return all(abs(x - y) <= AVG_COLOR_TOLERANCE for x, y in zip(a.avg_color, b.avg_color))


def mean_color_distance(a: MediaFile, b: MediaFile) -> float | None:
    """Mean absolute per-channel difference, or ``None`` without colour data."""
    if a.avg_color is None or b.avg_color is None:
        return None
    return sum(abs(x - y) for x, y in zip(a.avg_color, b.avg_color)) / 3.0


def is_low_detail_similar(
    a: MediaFile,
    b: MediaFile,
    *,
    tolerance: float = LOW_DETAIL_COLOR_TOLERANCE,
) -> bool:
    """Compare two flat images by colour.

    Only meaningful when at least one side is low-detail; a photograph and a
    blank page can share a mean colour without being remotely alike, so both
    sides must be flat.
    """
    if not (a.is_low_detail and b.is_low_detail):
        return False
    distance = mean_color_distance(a, b)
    return distance is not None and distance <= tolerance


def is_perceptually_similar(
    a: MediaFile,
    b: MediaFile,
    *,
    phash_threshold: int = PHASH_THRESHOLD,
    dhash_threshold: int = DHASH_THRESHOLD,
) -> bool:
    """Whether two images match on both pHash and dHash.

    Requiring *both* is deliberate: pHash alone pairs up unrelated images with
    similar frequency content, and dHash alone pairs up images with similar
    gradients.  Agreement between the two is a much stronger signal.

    Low-detail images have no usable perceptual hash, so they are routed to
    :func:`is_low_detail_similar` (mean colour) instead.
    """
    if a.is_low_detail or b.is_low_detail:
        return is_low_detail_similar(a, b)
    if not a.phash or not b.phash or not a.dhash or not b.dhash:
        return False
    if not _avg_colors_close(a, b):
        return False
    return (
        hamming_distance(a.phash, b.phash) <= phash_threshold
        and hamming_distance(a.dhash, b.dhash) <= dhash_threshold
    )


def is_similar_video(
    a: MediaFile,
    b: MediaFile,
    *,
    frame_threshold: int = VIDEO_FRAME_THRESHOLD,
) -> bool:
    """Whether two videos share a representative frame *and* a duration."""
    if a.kind is not MediaKind.VIDEO or b.kind is not MediaKind.VIDEO:
        return False
    if not durations_match(a.duration, b.duration):
        return False
    if not a.phash or not b.phash:
        return False
    return hamming_distance(a.phash, b.phash) <= frame_threshold


def is_embedding_similar(
    a: MediaFile,
    b: MediaFile,
    *,
    threshold: float = EMBEDDING_THRESHOLD,
) -> bool:
    """Hook for CLIP/DINoV2-style matching.

    Always ``False`` in practice because nothing populates ``MediaFile.embedding``
    -- the model weights are not fetchable in this environment.  Wiring in
    ``open_clip_torch`` upstream is all that is needed to make this live.
    """
    if a.embedding is None or b.embedding is None:
        return False
    return cosine_similarity(a.embedding, b.embedding) >= threshold


def pixel_rms(a: tuple[int, ...] | None, b: tuple[int, ...] | None) -> float | None:
    """RMS difference between two greyscale signatures.  ``None`` if unusable."""
    if not a or not b or len(a) != len(b):
        return None
    total = sum((x - y) ** 2 for x, y in zip(a, b))
    return (total / len(a)) ** 0.5


def pixels_agree(
    a: MediaFile,
    b: MediaFile,
    *,
    threshold: float = PIXEL_RMS_THRESHOLD,
) -> bool:
    """Confirm a hash match against the actual pixels.

    Returns ``True`` when the images cannot be compared: a pair that already
    passed the hash test is kept for the user to review rather than silently
    dropped because a file could not be re-read.
    """
    from .hasher import pixel_signature

    distance = pixel_rms(pixel_signature(a.path), pixel_signature(b.path))
    if distance is None:
        return True
    return distance <= threshold


def perceptual_confidence(a: MediaFile, b: MediaFile) -> float:
    """Confidence for a perceptual match, on whichever signal produced it."""
    if a.is_low_detail or b.is_low_detail:
        distance = mean_color_distance(a, b)
        if distance is None:
            return 0.0
        return threshold_confidence(distance, LOW_DETAIL_COLOR_TOLERANCE)
    if not a.phash or not b.phash:
        return 0.0
    return threshold_confidence(hamming_distance(a.phash, b.phash), PHASH_THRESHOLD)


def compare(a: MediaFile, b: MediaFile) -> tuple[MatchKind, float] | None:
    """Classify a pair, strongest evidence first.  ``None`` means "not a match"."""
    if is_exact_duplicate(a, b):
        return (MatchKind.EXACT, 1.0)
    if is_similar_video(a, b):
        return (
            MatchKind.VIDEO_FRAME,
            threshold_confidence(hamming_distance(a.phash, b.phash), VIDEO_FRAME_THRESHOLD),
        )
    if is_perceptually_similar(a, b):
        return (MatchKind.PERCEPTUAL, perceptual_confidence(a, b))
    if is_embedding_similar(a, b):
        return (MatchKind.EMBEDDING, cosine_similarity(a.embedding, b.embedding))
    return None
