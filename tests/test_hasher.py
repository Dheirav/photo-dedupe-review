from __future__ import annotations

import hashlib

import pytest

from core.hasher import (
    LOW_DETAIL_STD_THRESHOLD,
    compute_avg_color,
    detail_score,
    hash_file,
    is_low_detail,
    perceptual_hashes,
    sha256_file,
)
from core.models import MediaFile, MediaKind
from core.similarity import is_perceptually_similar


def test_sha256_matches_hashlib(tmp_path):
    target = tmp_path / "blob.bin"
    payload = b"some bytes" * 1000
    target.write_bytes(payload)

    assert sha256_file(target) == hashlib.sha256(payload).hexdigest()


def test_sha256_streams_in_small_chunks(tmp_path):
    target = tmp_path / "blob.bin"
    payload = b"abcdefgh" * 5000
    target.write_bytes(payload)

    assert sha256_file(target, chunk_size=64) == hashlib.sha256(payload).hexdigest()


def test_identical_files_share_a_digest(tmp_path):
    a, b = tmp_path / "a.bin", tmp_path / "b.bin"
    a.write_bytes(b"same")
    b.write_bytes(b"same")
    assert sha256_file(a) == sha256_file(b)


def test_avg_color_of_a_solid_image(image_factory):
    path = image_factory("red.png", color=(255, 0, 0), noise=False)
    assert compute_avg_color(path) == (255, 0, 0)


def test_flat_image_is_flagged_low_detail(image_factory):
    flat = image_factory("flat.png", color=(128, 128, 128), noise=False)
    assert detail_score(flat) == pytest.approx(0.0, abs=0.01)
    assert is_low_detail(flat)


def test_textured_image_is_not_low_detail(image_factory):
    busy = image_factory("busy.png", color=(120, 90, 60), noise=True)
    assert detail_score(busy) > LOW_DETAIL_STD_THRESHOLD
    assert not is_low_detail(busy)


def test_flat_images_skip_perceptual_hashing(image_factory):
    """The low-detail gate must run before the expensive pHash work."""
    flat = image_factory("flat.png", color=(200, 200, 200), noise=False)
    media = MediaFile(path=flat, size=flat.stat().st_size, mtime=0.0, kind=MediaKind.IMAGE)

    hash_file(media)

    assert media.sha256 is not None, "exact matching still applies to flat images"
    assert media.is_low_detail
    assert media.phash is None and media.dhash is None


def test_two_different_flat_images_do_not_match(image_factory):
    """Regression: the flat-colour false positive found during testing."""
    white = image_factory("white.png", color=(255, 255, 255), noise=False)
    black = image_factory("black.png", color=(0, 0, 0), noise=False)

    media_a = MediaFile(path=white, size=1, mtime=0.0, kind=MediaKind.IMAGE)
    media_b = MediaFile(path=black, size=1, mtime=0.0, kind=MediaKind.IMAGE)
    hash_file(media_a)
    hash_file(media_b)

    assert not is_perceptually_similar(media_a, media_b)


def test_perceptual_hashes_are_stable_for_the_same_image(image_factory):
    path = image_factory("busy.png")
    assert perceptual_hashes(path) == perceptual_hashes(path)


def test_visually_similar_images_match(image_factory):
    """A re-saved / slightly rescaled copy should still be caught."""
    PIL = pytest.importorskip("PIL.Image")
    original = image_factory("orig.png", color=(80, 140, 200), noise=True)

    resized_path = original.parent / "resized.png"
    with PIL.open(original) as img:
        img.resize((72, 72)).save(resized_path)

    a = MediaFile(path=original, size=1, mtime=0.0, kind=MediaKind.IMAGE)
    b = MediaFile(path=resized_path, size=1, mtime=0.0, kind=MediaKind.IMAGE)
    hash_file(a)
    hash_file(b)

    assert is_perceptually_similar(a, b)


def test_unreadable_file_records_an_error(tmp_path):
    missing = tmp_path / "gone.jpg"
    media = MediaFile(path=missing, size=0, mtime=0.0, kind=MediaKind.IMAGE)

    hash_file(media)

    assert media.error is not None
    assert media.sha256 is None


def test_corrupt_image_still_gets_a_sha256(tmp_path):
    corrupt = tmp_path / "corrupt.jpg"
    corrupt.write_bytes(b"definitely not a jpeg")
    media = MediaFile(path=corrupt, size=21, mtime=0.0, kind=MediaKind.IMAGE)

    hash_file(media)

    assert media.sha256 == hashlib.sha256(b"definitely not a jpeg").hexdigest()
    assert media.phash is None


def test_exif_rotated_copy_hashes_the_same(tmp_path):
    """A phone photo and a physically-rotated copy are the same picture."""
    PIL = pytest.importorskip("PIL.Image")
    from PIL import Image, ImageDraw

    upright = tmp_path / "upright.jpg"
    rotated = tmp_path / "rotated.jpg"

    img = Image.new("RGB", (400, 300), (60, 120, 190))
    draw = ImageDraw.Draw(img)
    draw.ellipse([30, 30, 180, 160], fill=(230, 90, 60))
    draw.rectangle([220, 180, 370, 280], fill=(40, 200, 120))
    img.save(upright, quality=92)

    exif = Image.Exif()
    exif[274] = 6                      # "rotate this back when displaying"
    img.transpose(Image.Transpose.ROTATE_90).save(rotated, quality=92, exif=exif)

    a = MediaFile(path=upright, size=1, mtime=0.0, kind=MediaKind.IMAGE)
    b = MediaFile(path=rotated, size=1, mtime=0.0, kind=MediaKind.IMAGE)
    hash_file(a)
    hash_file(b)

    assert a.phash == b.phash
    assert is_perceptually_similar(a, b)


def test_image_without_exif_still_hashes(tmp_path, image_factory):
    """exif_transpose must not break plain images that carry no EXIF."""
    path = image_factory("plain.png")
    media = MediaFile(path=path, size=1, mtime=0.0, kind=MediaKind.IMAGE)

    hash_file(media)

    assert media.phash is not None
