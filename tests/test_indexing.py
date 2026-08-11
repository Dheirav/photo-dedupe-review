"""The candidate-generation shortcuts must not change *which* pairs match.

``core.grouping`` no longer compares every image against every other one; it
uses a banded pHash index for images and a duration-sorted sweep for videos.
Both are meant to be lossless, so these tests hold them against the exhaustive
comparison they replaced.
"""

from __future__ import annotations

import random

import pytest

from core.grouping import (
    _band_sizes,
    _duration_candidates,
    _pairwise_similar,
    _phash_candidates,
)
from core.models import MediaFile, MediaKind
from core.similarity import (
    PHASH_THRESHOLD,
    hamming_distance,
    is_perceptually_similar,
    is_similar_video,
)
from pathlib import Path


def _image(index: int, phash: str, dhash: str | None = None) -> MediaFile:
    return MediaFile(
        path=Path(f"/img{index}.jpg"), size=1000 + index, mtime=0.0,
        kind=MediaKind.IMAGE, sha256=f"sha{index}",
        phash=phash, dhash=dhash if dhash is not None else phash,
    )


def _flip_bits(value: int, count: int, rng: random.Random, width: int = 64) -> int:
    for bit in rng.sample(range(width), count):
        value ^= 1 << bit
    return value


def _hex64(value: int) -> str:
    return f"{value:016x}"


def test_band_sizes_cover_every_bit():
    for bands in range(1, 20):
        sizes = _band_sizes(64, bands)
        assert len(sizes) == bands
        assert sum(sizes) == 64
        assert max(sizes) - min(sizes) <= 1


def test_index_finds_every_pair_within_the_threshold():
    """Pigeonhole guarantee: threshold+1 bands cannot all differ."""
    rng = random.Random(20240811)
    base = rng.getrandbits(64)

    files = [_image(0, _hex64(base))]
    for index in range(1, PHASH_THRESHOLD + 1):
        # Exactly `index` bits away -- index == PHASH_THRESHOLD is the boundary.
        files.append(_image(index, _hex64(_flip_bits(base, index, rng))))

    candidates = _phash_candidates(files, list(range(len(files))), PHASH_THRESHOLD)

    for j in range(1, len(files)):
        assert hamming_distance(files[0].phash, files[j].phash) <= PHASH_THRESHOLD
        assert (0, j) in candidates, f"missed a pair {j} bits apart"


def test_index_matches_brute_force_on_a_random_corpus():
    rng = random.Random(99)
    files: list[MediaFile] = []

    # Clusters of near-identical hashes, plus unrelated noise.
    for cluster in range(12):
        base = rng.getrandbits(64)
        files.append(_image(len(files), _hex64(base)))
        for _ in range(rng.randint(1, 3)):
            files.append(_image(len(files), _hex64(_flip_bits(base, rng.randint(0, 6), rng))))
    for _ in range(120):
        files.append(_image(len(files), _hex64(rng.getrandbits(64))))

    indices = list(range(len(files)))

    brute = {
        (i, j)
        for position, i in enumerate(indices)
        for j in indices[position + 1:]
        if is_perceptually_similar(files[i], files[j])
    }
    indexed = {
        (i, j)
        for (i, j) in _phash_candidates(files, indices, PHASH_THRESHOLD)
        if is_perceptually_similar(files[i], files[j])
    }

    assert indexed == brute
    assert brute, "the corpus should contain some real matches"


def test_index_prunes_work():
    """It must actually look at fewer pairs than the exhaustive sweep."""
    rng = random.Random(7)
    files = [_image(i, _hex64(rng.getrandbits(64))) for i in range(400)]
    indices = list(range(len(files)))

    exhaustive = len(indices) * (len(indices) - 1) // 2
    considered = len(_phash_candidates(files, indices, PHASH_THRESHOLD))

    assert considered < exhaustive / 10


def _video(index: int, duration: float, phash: str) -> MediaFile:
    return MediaFile(
        path=Path(f"/v{index}.mp4"), size=1000, mtime=0.0, kind=MediaKind.VIDEO,
        sha256=f"sha{index}", duration=duration, phash=phash,
    )


def test_duration_sweep_matches_brute_force():
    rng = random.Random(5)
    base = rng.getrandbits(64)
    files = [
        _video(0, 60.0, _hex64(base)),
        _video(1, 61.0, _hex64(_flip_bits(base, 2, rng))),   # same length, similar
        _video(2, 62.0, _hex64(rng.getrandbits(64))),        # same length, different
        _video(3, 600.0, _hex64(base)),                      # identical frame, wrong length
        _video(4, 3.0, _hex64(base)),
    ]
    indices = list(range(len(files)))

    brute = {
        (i, j)
        for position, i in enumerate(indices)
        for j in indices[position + 1:]
        if is_similar_video(files[i], files[j])
    }
    swept = {
        (i, j)
        for (i, j) in _duration_candidates(files, indices)
        if is_similar_video(files[i], files[j])
    }

    assert swept == brute
    assert (0, 1) in brute
    assert (0, 3) not in brute


def test_pairwise_similar_still_skips_exact_duplicates():
    identical = "a" * 16
    files = [
        _image(0, identical), _image(1, identical),
    ]
    files[1].sha256 = files[0].sha256  # byte-identical

    assert _pairwise_similar(files) == []
