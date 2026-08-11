from __future__ import annotations

import json
from pathlib import Path

from core.models import Decision, DuplicateGroup, GroupMember, MediaFile, ScanResult
from core.report import (
    append_deletion_log,
    build_report,
    format_text_report,
    human_bytes,
    read_deletion_log,
    write_report,
)


def _result(make_media) -> ScanResult:
    members = [
        GroupMember(file=make_media("/a.jpg", size=100), decision=Decision.KEEP),
        GroupMember(file=make_media("/b.jpg", size=100), decision=Decision.DELETE),
    ]
    group = DuplicateGroup(
        group_id=1, members=members, recommended_keep=Path("/a.jpg")
    )
    return ScanResult(root=Path("/photos"), groups=[group], scanned_files=2)


def test_human_bytes_formatting():
    assert human_bytes(0) == "0 B"
    assert human_bytes(512) == "512 B"
    assert human_bytes(1536) == "1.5 KB"
    assert human_bytes(5 * 1024 ** 3) == "5.0 GB"


def test_report_contains_decisions(make_media):
    report = build_report(_result(make_media))

    assert report["group_count"] == 1
    assert report["scanned_files"] == 2
    decisions = [f["decision"] for f in report["groups"][0]["files"]]
    assert decisions == ["keep", "delete"]


def test_report_is_json_serialisable(make_media, tmp_path):
    path = write_report(_result(make_media), directory=tmp_path)

    assert path.exists()
    loaded = json.loads(path.read_text())
    assert loaded["root"] == str(Path("/photos"))


def test_text_report_marks_the_recommendation(make_media):
    text = format_text_report(_result(make_media))
    assert str(Path("/a.jpg")) in text
    assert "keep" in text and "delete" in text
    assert "*" in text


def test_deletion_log_appends_rather_than_overwrites(tmp_path):
    append_deletion_log([Path("/a.jpg")], bytes_freed=100, directory=tmp_path)
    append_deletion_log([Path("/b.jpg"), Path("/c.jpg")], bytes_freed=250, directory=tmp_path)

    entries = read_deletion_log(directory=tmp_path)
    assert len(entries) == 2
    assert entries[0]["paths"] == [str(Path("/a.jpg"))]
    assert entries[1]["file_count"] == 2
    assert entries[1]["bytes_freed"] == 250


def test_deletion_log_records_the_method(tmp_path):
    append_deletion_log([Path("/a.jpg")], bytes_freed=1, directory=tmp_path)
    assert read_deletion_log(directory=tmp_path)[0]["method"] == "send2trash"


def test_deletion_log_records_failures(tmp_path):
    append_deletion_log(
        [Path("/a.jpg")],
        bytes_freed=1,
        directory=tmp_path,
        failed=[(Path("/b.jpg"), "permission denied")],
    )
    entry = read_deletion_log(directory=tmp_path)[0]
    assert entry["failed"][0]["error"] == "permission denied"


def test_reading_a_missing_log_returns_empty(tmp_path):
    assert read_deletion_log(directory=tmp_path / "nope") == []


def test_malformed_log_lines_are_skipped(tmp_path):
    append_deletion_log([Path("/a.jpg")], bytes_freed=1, directory=tmp_path)
    with open(tmp_path / "deletions.log", "a", encoding="utf-8") as handle:
        handle.write("this is not json\n")

    assert len(read_deletion_log(directory=tmp_path)) == 1
