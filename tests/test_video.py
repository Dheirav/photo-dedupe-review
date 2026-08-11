"""Video probing.  Skipped when OpenCV cannot write a test clip."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.models import MediaFile, MediaKind
from core.video import (
    analyze_video,
    durations_match,
    extract_middle_frame,
    probe_duration,
)


@pytest.fixture
def video_factory(tmp_path):
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")

    def _make(name: str, *, frames: int = 30, fps: int = 10, shade: int = 200) -> Path:
        path = tmp_path / name
        writer = cv2.VideoWriter(
            str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (64, 64)
        )
        if not writer.isOpened():
            pytest.skip("no usable video encoder in this environment")
        for index in range(frames):
            frame = np.zeros((64, 64, 3), dtype=np.uint8)
            # A moving block so the middle frame is distinguishable.
            offset = (index * 2) % 32
            frame[offset:offset + 24, 10:40] = shade
            writer.write(frame)
        writer.release()
        if not path.exists() or path.stat().st_size == 0:
            pytest.skip("video encoding produced no output")
        return path

    return _make


def test_probe_duration(video_factory):
    path = video_factory("clip.mp4", frames=30, fps=10)
    duration = probe_duration(path)
    assert duration is not None
    assert duration == pytest.approx(3.0, abs=0.5)


def test_probe_duration_of_a_non_video(tmp_path):
    bogus = tmp_path / "not.mp4"
    bogus.write_bytes(b"nope")
    assert probe_duration(bogus) is None


def test_extract_middle_frame(video_factory):
    frame = extract_middle_frame(video_factory("clip.mp4"))
    assert frame is not None
    assert frame.size == (64, 64)


def test_analyze_video_fills_duration_and_hashes(video_factory):
    path = video_factory("clip.mp4")
    media = MediaFile(path=path, size=path.stat().st_size, mtime=0.0, kind=MediaKind.VIDEO)

    analyze_video(media)

    assert media.duration is not None
    assert media.phash is not None


def test_analyze_video_ignores_images(tmp_path):
    media = MediaFile(path=tmp_path / "a.jpg", size=1, mtime=0.0, kind=MediaKind.IMAGE)
    analyze_video(media)
    assert media.duration is None


def test_duration_tolerance_boundaries():
    assert durations_match(100.0, 100.0)
    assert durations_match(100.0, 95.0)       # exactly 5% of the longer value
    assert not durations_match(100.0, 94.0)
    assert not durations_match(100.0, None)
