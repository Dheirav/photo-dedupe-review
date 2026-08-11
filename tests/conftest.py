"""Shared fixtures.  Image fixtures are skipped cleanly when Pillow is absent."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.models import Decision, DuplicateGroup, GroupMember, MediaFile, MediaKind


@pytest.fixture
def make_media():
    """Build a ``MediaFile`` without touching the filesystem."""

    def _make(
        path: str,
        *,
        size: int = 1000,
        mtime: float = 1_600_000_000.0,
        kind: MediaKind = MediaKind.IMAGE,
        **kwargs,
    ) -> MediaFile:
        return MediaFile(path=Path(path), size=size, mtime=mtime, kind=kind, **kwargs)

    return _make


@pytest.fixture
def make_group(make_media):
    """Build a group of undecided members."""

    def _make(paths: list[str], *, group_id: int = 1, **kwargs) -> DuplicateGroup:
        members = [
            GroupMember(file=make_media(p, **kwargs), decision=Decision.UNDECIDED)
            for p in paths
        ]
        return DuplicateGroup(group_id=group_id, members=members)

    return _make


@pytest.fixture
def image_factory(tmp_path):
    """Write real image files so hashing paths get exercised end to end."""
    PIL = pytest.importorskip("PIL.Image")
    draw_module = pytest.importorskip("PIL.ImageDraw")

    def _make(name: str, color=(200, 30, 30), size=(96, 96), noise: bool = True) -> Path:
        img = PIL.new("RGB", size, color)
        if noise:
            # A photo-like image: a smooth two-axis gradient plus a couple of
            # solid shapes.  Deliberately *not* a checkerboard -- periodic
            # patterns alias under resampling and make pHash unstable, which
            # would have the resize test measuring the resampler instead of
            # the hash.
            width, height = size
            pixels = img.load()
            for x in range(width):
                for y in range(height):
                    shift = (
                        int(70 * (x / max(1, width - 1)))
                        + int(50 * (y / max(1, height - 1)))
                        - 60
                    )
                    r, g, b = pixels[x, y]
                    pixels[x, y] = (
                        max(0, min(255, r + shift)),
                        max(0, min(255, g + shift)),
                        max(0, min(255, b + shift)),
                    )
            draw = draw_module.Draw(img)
            draw.ellipse(
                [width * 0.15, height * 0.2, width * 0.55, height * 0.6],
                fill=(min(255, color[0] + 90), max(0, color[1] - 40), color[2]),
            )
            draw.rectangle(
                [width * 0.6, height * 0.65, width * 0.9, height * 0.9],
                fill=(max(0, color[0] - 60), min(255, color[1] + 70), max(0, color[2] - 50)),
            )
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path)
        return path

    return _make
