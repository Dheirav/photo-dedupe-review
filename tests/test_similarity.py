from __future__ import annotations

import pytest

from core.models import MatchKind, MediaKind
from core.similarity import (
    compare,
    cosine_similarity,
    hamming_distance,
    hash_similarity,
    is_embedding_similar,
    is_exact_duplicate,
    is_perceptually_similar,
    is_similar_video,
)
from core.video import durations_match


def test_hamming_distance_counts_differing_bits():
    assert hamming_distance("00", "00") == 0
    assert hamming_distance("00", "01") == 1
    assert hamming_distance("00", "ff") == 8
    assert hamming_distance("f0f0f0f0f0f0f0f0", "f0f0f0f0f0f0f0f0") == 0


def test_hamming_distance_rejects_mismatched_widths():
    with pytest.raises(ValueError):
        hamming_distance("ff", "ffff")


def test_hash_similarity_is_one_for_identical_hashes():
    assert hash_similarity("abcdef0123456789", "abcdef0123456789") == 1.0
    assert hash_similarity("00", "ff") == 0.0


def test_exact_duplicate_requires_both_digests(make_media):
    a = make_media("/a.jpg", sha256="deadbeef")
    b = make_media("/b.jpg", sha256="deadbeef")
    c = make_media("/c.jpg", sha256=None)

    assert is_exact_duplicate(a, b)
    assert not is_exact_duplicate(a, c)


def test_perceptual_match_needs_both_phash_and_dhash_to_agree(make_media):
    a = make_media("/a.jpg", phash="0000000000000000", dhash="0000000000000000")
    close = make_media("/b.jpg", phash="0000000000000001", dhash="0000000000000003")
    # pHash agrees but dHash is wildly different -- not a match.
    conflicting = make_media("/c.jpg", phash="0000000000000001", dhash="ffffffffffffffff")

    assert is_perceptually_similar(a, close)
    assert not is_perceptually_similar(a, conflicting)


def test_low_detail_images_match_on_colour_not_hash(make_media):
    """Flat images have no usable pHash, so they are compared on mean colour."""
    a = make_media("/blank1.png", is_low_detail=True, avg_color=(250, 250, 250))
    b = make_media("/blank2.png", is_low_detail=True, avg_color=(245, 248, 250))

    assert is_perceptually_similar(a, b)


def test_flat_images_of_different_colours_do_not_match(make_media):
    """The flat-colour false positive this project hit during testing."""
    white = make_media("/white.png", is_low_detail=True, avg_color=(255, 255, 255))
    black = make_media("/black.png", is_low_detail=True, avg_color=(0, 0, 0))

    assert not is_perceptually_similar(white, black)

    # ...but identical bytes are still caught by SHA-256.
    white.sha256 = black.sha256 = "same"
    assert compare(white, black) == (MatchKind.EXACT, 1.0)


def test_a_flat_image_never_matches_a_detailed_one(make_media):
    """Mean colour alone is far too weak a signal across different content."""
    flat = make_media("/blank.png", is_low_detail=True, avg_color=(128, 128, 128))
    photo = make_media("/photo.jpg", phash="0" * 16, dhash="0" * 16, avg_color=(128, 128, 128))

    assert not is_perceptually_similar(flat, photo)
    assert not is_perceptually_similar(photo, flat)


def test_low_detail_without_colour_data_cannot_match(make_media):
    a = make_media("/blank1.png", is_low_detail=True)
    b = make_media("/blank2.png", is_low_detail=True)
    assert not is_perceptually_similar(a, b)


def test_avg_color_gate_rejects_differently_coloured_matches(make_media):
    a = make_media("/a.jpg", phash="0" * 16, dhash="0" * 16, avg_color=(10, 10, 10))
    b = make_media("/b.jpg", phash="0" * 16, dhash="0" * 16, avg_color=(200, 10, 10))
    assert not is_perceptually_similar(a, b)


def test_videos_need_matching_durations(make_media):
    a = make_media("/a.mp4", kind=MediaKind.VIDEO, phash="0" * 16, duration=60.0)
    same_length = make_media("/b.mp4", kind=MediaKind.VIDEO, phash="0" * 16, duration=61.0)
    different = make_media("/c.mp4", kind=MediaKind.VIDEO, phash="0" * 16, duration=600.0)

    assert is_similar_video(a, same_length)
    assert not is_similar_video(a, different)


def test_durations_match_tolerance():
    assert durations_match(100.0, 104.0)      # 4% apart
    assert not durations_match(100.0, 110.0)  # 10% apart
    assert not durations_match(None, 100.0)
    assert not durations_match(0.0, 0.0)


def test_cosine_similarity_basics():
    assert cosine_similarity([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine_similarity([1, 0], [0, 1]) == pytest.approx(0.0)
    assert cosine_similarity([0, 0], [1, 1]) == 0.0


def test_embedding_hook_is_inert_without_embeddings(make_media):
    """The CLIP hook exists but nothing populates it -- it must not misfire."""
    a = make_media("/a.jpg")
    b = make_media("/b.jpg")
    assert a.embedding is None and b.embedding is None
    assert not is_embedding_similar(a, b)

    a.embedding = [1.0, 0.0, 0.0]
    b.embedding = [1.0, 0.0, 0.0]
    assert is_embedding_similar(a, b)


def test_compare_prefers_exact_over_perceptual(make_media):
    a = make_media("/a.jpg", sha256="x", phash="0" * 16, dhash="0" * 16)
    b = make_media("/b.jpg", sha256="x", phash="f" * 16, dhash="f" * 16)
    assert compare(a, b) == (MatchKind.EXACT, 1.0)


def test_compare_returns_none_for_unrelated_files(make_media):
    a = make_media("/a.jpg", sha256="x", phash="0" * 16, dhash="0" * 16)
    b = make_media("/b.jpg", sha256="y", phash="f" * 16, dhash="f" * 16)
    assert compare(a, b) is None


def test_threshold_confidence_is_graduated():
    """A match sitting on the threshold should read as marginal, not certain."""
    from core.similarity import threshold_confidence

    assert threshold_confidence(0, 8) == 1.0
    assert threshold_confidence(8, 8) == 0.5      # exactly at the limit
    assert threshold_confidence(16, 8) == 0.0
    assert threshold_confidence(4, 8) == 0.75


def test_threshold_confidence_beats_raw_hash_similarity(make_media):
    """The old scaling made a borderline match look near-certain."""
    from core.similarity import hash_similarity, threshold_confidence

    borderline = "0" * 16, "00000000000000ff"   # 8 bits apart
    assert hash_similarity(*borderline) == 0.875
    assert threshold_confidence(8, 8) == 0.5


def test_mean_color_distance():
    from core.similarity import mean_color_distance
    from core.models import MediaFile
    from pathlib import Path

    def media(color):
        return MediaFile(path=Path("/x"), size=1, mtime=0.0, avg_color=color)

    assert mean_color_distance(media((0, 0, 0)), media((30, 30, 30))) == 30.0
    assert mean_color_distance(media(None), media((1, 1, 1))) is None
