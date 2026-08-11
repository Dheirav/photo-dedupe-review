"""Scan reports (JSON + human-readable) and the append-only deletion log.

The deletion log is opened in append mode and never rewritten, so it stays a
usable record of what this tool removed even across many sessions.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .models import Decision, DuplicateGroup, ScanResult

REPORT_DIR = Path.home() / ".media_dup_review"
DELETION_LOG_NAME = "deletions.log"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def human_bytes(size: float) -> str:
    """Format a byte count for display."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024.0 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def group_to_dict(group: DuplicateGroup) -> dict:
    return {
        "group_id": group.group_id,
        "match_kind": group.match_kind.value,
        "confidence": round(group.confidence, 4),
        "recommended_keep": str(group.recommended_keep) if group.recommended_keep else None,
        "files": [
            {
                "path": str(member.path),
                "size": member.file.size,
                "mtime": member.file.mtime,
                "decision": member.decision.value,
                "width": member.file.width,
                "height": member.file.height,
                "duration": member.file.duration,
                "sha256": member.file.sha256,
            }
            for member in group.members
        ],
    }


def build_report(result: ScanResult) -> dict:
    """The JSON-serialisable form of a scan."""
    return {
        "generated_at": _now(),
        "root": str(result.root),
        "scanned_files": result.scanned_files,
        "skipped_files": result.skipped_files,
        "duration_seconds": round(result.duration_seconds, 3),
        "cancelled": result.cancelled,
        "group_count": len(result.groups),
        "duplicate_file_count": result.duplicate_file_count,
        "errors": [{"path": str(path), "error": message} for path, message in result.errors],
        "groups": [group_to_dict(group) for group in result.groups],
    }


def write_report(result: ScanResult, *, directory: Path | None = None) -> Path:
    """Write a timestamped JSON report and return its path.

    ``directory`` is resolved at call time, not bound as a default argument, so
    REPORT_DIR can be redirected (tests must never write into the user's real
    ``~/.media_dup_review``).
    """
    directory = Path(directory) if directory is not None else Path(REPORT_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"scan-{stamp}.json"
    path.write_text(json.dumps(build_report(result), indent=2), encoding="utf-8")
    return path


def format_text_report(result: ScanResult) -> str:
    """A short plain-text summary, for the console and the summary dialog."""
    lines = [
        f"Scan of {result.root}",
        f"  files scanned      : {result.scanned_files}",
        f"  duplicate groups   : {len(result.groups)}",
        f"  files in groups    : {result.duplicate_file_count}",
        f"  bytes in groups    : {human_bytes(result.total_group_bytes)}",
        f"  errors             : {len(result.errors)}",
        f"  duration           : {result.duration_seconds:.1f}s"
        + (" (cancelled)" if result.cancelled else ""),
    ]
    for group in result.groups:
        lines.append(
            f"\nGroup {group.group_id} [{group.match_kind.value}, "
            f"confidence {group.confidence:.2f}]"
        )
        for member in group.members:
            marker = {
                Decision.KEEP: "keep  ",
                Decision.DELETE: "delete",
                Decision.UNDECIDED: "      ",
            }[member.decision]
            star = " *" if member.path == group.recommended_keep else "  "
            lines.append(f"  {marker}{star} {human_bytes(member.file.size):>9}  {member.path}")
    return "\n".join(lines)


def append_deletion_log(
    paths: list[Path],
    *,
    bytes_freed: int,
    directory: Path | None = None,
    failed: list[tuple[Path, str]] | None = None,
) -> Path:
    """Append one JSON line per deletion batch.  Never rewrites the file."""
    directory = Path(directory) if directory is not None else Path(REPORT_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / DELETION_LOG_NAME

    entry = {
        "timestamp": _now(),
        "method": "send2trash",
        "file_count": len(paths),
        "bytes_freed": bytes_freed,
        "paths": [str(p) for p in paths],
    }
    if failed:
        entry["failed"] = [{"path": str(p), "error": e} for p, e in failed]

    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")
    return log_path


def read_deletion_log(*, directory: Path | None = None) -> list[dict]:
    """Parse the append-only log back into entries; malformed lines are skipped."""
    base = Path(directory) if directory is not None else Path(REPORT_DIR)
    log_path = base / DELETION_LOG_NAME
    if not log_path.exists():
        return []

    entries: list[dict] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries
