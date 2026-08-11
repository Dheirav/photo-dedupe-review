from __future__ import annotations

from pathlib import Path

import pytest

from core.models import MediaKind
from core.scanner import classify, iter_files, scan_directory


def test_classify_by_extension():
    assert classify(Path("/x/a.JPG")) is MediaKind.IMAGE
    assert classify(Path("/x/a.mp4")) is MediaKind.VIDEO
    assert classify(Path("/x/a.txt")) is MediaKind.OTHER


def test_scan_finds_files_recursively(tmp_path):
    (tmp_path / "nested" / "deeper").mkdir(parents=True)
    (tmp_path / "top.jpg").write_bytes(b"x")
    (tmp_path / "nested" / "mid.png").write_bytes(b"x")
    (tmp_path / "nested" / "deeper" / "low.mp4").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("ignored")

    found = {f.path.name for f in scan_directory(tmp_path, read_exif_data=False)}
    assert found == {"top.jpg", "mid.png", "low.mp4"}


def test_scan_skips_dot_and_vcs_directories(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "blob.jpg").write_bytes(b"x")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "logo.png").write_bytes(b"x")
    (tmp_path / "real.jpg").write_bytes(b"x")

    found = {f.path.name for f in scan_directory(tmp_path, read_exif_data=False)}
    assert found == {"real.jpg"}


def test_scan_records_metadata(tmp_path):
    target = tmp_path / "a.jpg"
    target.write_bytes(b"0123456789")

    media = scan_directory(tmp_path, read_exif_data=False)[0]
    assert media.size == 10
    assert media.mtime > 0
    assert media.kind is MediaKind.IMAGE


def test_corrupt_image_is_recorded_not_raised(tmp_path):
    """A truncated JPEG must not abort the scan."""
    (tmp_path / "corrupt.jpg").write_bytes(b"not actually a jpeg")
    (tmp_path / "fine.mp4").write_bytes(b"x")

    results = scan_directory(tmp_path, read_exif_data=False)
    by_name = {f.path.name: f for f in results}

    assert len(results) == 2, "the scan continued past the corrupt file"
    assert by_name["corrupt.jpg"].error is not None


def test_scan_is_cancellable(tmp_path):
    for index in range(20):
        (tmp_path / f"{index}.jpg").write_bytes(b"x")

    seen: list[int] = []

    def cancel_after_three() -> bool:
        seen.append(1)
        return len(seen) > 3

    results = scan_directory(
        tmp_path, read_exif_data=False, should_cancel=cancel_after_three
    )
    assert len(results) < 20


def test_scan_reports_progress(tmp_path):
    for index in range(3):
        (tmp_path / f"{index}.jpg").write_bytes(b"x")

    calls: list[int] = []
    scan_directory(
        tmp_path, read_exif_data=False, progress=lambda count, path: calls.append(count)
    )
    assert calls == [1, 2, 3]


def test_scan_rejects_a_non_directory(tmp_path):
    target = tmp_path / "file.jpg"
    target.write_bytes(b"x")
    with pytest.raises(NotADirectoryError):
        scan_directory(target)


def test_symlinks_are_not_followed(tmp_path):
    real = tmp_path / "real.jpg"
    real.write_bytes(b"x")
    link = tmp_path / "link.jpg"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")

    found = list(iter_files(tmp_path))
    assert found == [real]


def test_scan_does_not_modify_the_tree(tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"payload")
    before = {p: p.stat().st_mtime for p in tmp_path.rglob("*")}

    scan_directory(tmp_path, read_exif_data=True)

    after = {p: p.stat().st_mtime for p in tmp_path.rglob("*")}
    assert before == after, "scanning must be strictly read-only"


def test_creation_time_is_recorded(tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"x")

    media = scan_directory(tmp_path, read_exif_data=False)[0]

    assert media.created_ts > 0
