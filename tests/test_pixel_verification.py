"""Hashes propose, pixels decide.

Perceptual hashes describe overall structure, so two different shots of the
same scene -- the burst photos every phone library is full of -- can land inside
the hash threshold.  Left unchecked this is the dominant false positive on real
photo libraries, which is why a hash match is confirmed against actual pixels.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.grouping import _pairwise_similar, build_groups
from core.hasher import hash_file, pixel_signature
from core.models import MediaFile, MediaKind
from core.similarity import PIXEL_RMS_THRESHOLD, pixel_rms, pixels_agree


def _media(path: Path, **kwargs) -> MediaFile:
    return MediaFile(
        path=path, size=path.stat().st_size, mtime=path.stat().st_mtime,
        kind=MediaKind.IMAGE, **kwargs,
    )


def test_pixel_rms_of_identical_signatures_is_zero():
    assert pixel_rms((1, 2, 3), (1, 2, 3)) == 0.0


def test_pixel_rms_rejects_unusable_input():
    assert pixel_rms(None, (1, 2)) is None
    assert pixel_rms((1, 2), (1, 2, 3)) is None
    assert pixel_rms((), ()) is None


def test_signature_is_stable_for_the_same_file(image_factory):
    path = image_factory("a.png")
    assert pixel_signature(path) == pixel_signature(path)
    assert len(pixel_signature(path)) == 32 * 32


def test_recompressed_copy_still_counts_as_a_duplicate(tmp_path, image_factory):
    """Re-encoding changes bytes and hashes slightly, but not the picture."""
    PIL = pytest.importorskip("PIL.Image")
    original = image_factory("orig.png", color=(90, 140, 60))

    recompressed = tmp_path / "recompressed.jpg"
    with PIL.open(original) as img:
        img.convert("RGB").save(recompressed, quality=40)

    assert pixels_agree(_media(original), _media(recompressed))


def test_resized_copy_still_counts_as_a_duplicate(tmp_path, image_factory):
    PIL = pytest.importorskip("PIL.Image")
    original = image_factory("orig.png", color=(40, 110, 190))

    smaller = tmp_path / "smaller.png"
    with PIL.open(original) as img:
        img.resize((img.width // 2, img.height // 2)).save(smaller)

    assert pixels_agree(_media(original), _media(smaller))


def test_different_pictures_are_rejected(image_factory):
    a = image_factory("a.png", color=(200, 40, 40))
    b = image_factory("b.png", color=(20, 60, 200))

    assert not pixels_agree(_media(a), _media(b))


def test_unreadable_file_is_given_the_benefit_of_the_doubt(tmp_path, image_factory):
    """A pair that passed the hash test is kept for review, not silently dropped."""
    real = image_factory("a.png")
    missing = tmp_path / "gone.png"

    stand_in = MediaFile(path=missing, size=1, mtime=0.0, kind=MediaKind.IMAGE)
    assert pixels_agree(_media(real), stand_in)


def test_hash_matched_but_visually_different_pair_is_not_grouped(image_factory):
    """The core case: identical hashes must not survive a pixel disagreement."""
    a = image_factory("scene_a.png", color=(200, 40, 40))
    b = image_factory("scene_b.png", color=(20, 60, 200))

    # Force the hash gate wide open so only the pixel check can reject them.
    shared = "0" * 16
    left = _media(a, phash=shared, dhash=shared, sha256="one", avg_color=(100, 100, 100))
    right = _media(b, phash=shared, dhash=shared, sha256="two", avg_color=(100, 100, 100))

    assert _pairwise_similar([left, right], verify_pixels=True) == []
    assert build_groups([left, right]) == []


def test_the_check_can_be_turned_off(image_factory):
    """Without verification the same pair groups -- that was the old behaviour."""
    a = image_factory("scene_a.png", color=(200, 40, 40))
    b = image_factory("scene_b.png", color=(20, 60, 200))

    shared = "0" * 16
    left = _media(a, phash=shared, dhash=shared, sha256="one", avg_color=(100, 100, 100))
    right = _media(b, phash=shared, dhash=shared, sha256="two", avg_color=(100, 100, 100))

    assert len(_pairwise_similar([left, right], verify_pixels=False)) == 1


def test_exact_duplicates_bypass_the_pixel_check(image_factory):
    """SHA-256 is proof; nothing may override it."""
    path = image_factory("a.png")
    left = _media(path, sha256="same")
    right = _media(path, sha256="same")

    groups = build_groups([left, right])
    assert len(groups) == 1


def test_threshold_sits_between_the_measured_populations():
    """Documented calibration: real duplicates <= 1.0, different shots >= 4.7."""
    assert 1.0 < PIXEL_RMS_THRESHOLD < 4.7
