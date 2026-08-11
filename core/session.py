"""Persisted review sessions, so a long review survives closing the app.

Reviewing thousands of groups is a multi-sitting job.  Decisions live on the
in-memory :class:`~core.models.DuplicateGroup` objects, so without this every
decision is lost when the window closes.

What is stored is only what the user explicitly chose: a path -> "keep"/"delete"
mapping.  UNDECIDED is never written, so restoring can never invent a decision
that was not made.  Restoring is also matched on ``(size, mtime)``, so a file
edited since the decision was made comes back as undecided rather than carrying
a stale judgement.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .models import Decision, DuplicateGroup

SESSION_DIR = Path.home() / ".media_dup_review" / "sessions"

# Bump if the stored shape changes incompatibly.
SESSION_VERSION = 1


def session_path(root: Path, *, directory: Path | None = None) -> Path:
    """Where the session for ``root`` lives.

    The filename embeds a hash of the absolute root so two folders never
    collide, with a readable prefix so the directory can be browsed by hand.
    """
    directory = Path(directory) if directory is not None else SESSION_DIR
    absolute = str(Path(root).resolve())
    digest = hashlib.sha256(absolute.encode("utf-8")).hexdigest()[:16]
    stem = Path(root).name or "root"
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in stem)[:40]
    return directory / f"{safe}-{digest}.json"


@dataclass
class RestoreOutcome:
    """What :func:`apply_to_groups` managed to put back."""

    restored: int = 0
    skipped_changed: int = 0
    skipped_missing: int = 0
    stale_paths: list[str] = field(default_factory=list)

    @property
    def had_anything(self) -> bool:
        return bool(self.restored or self.skipped_changed or self.skipped_missing)


def group_key(group: DuplicateGroup) -> str:
    """Stable identity for a group across scans.

    Group ids are positional and shift as a library changes, so notes are keyed
    on the membership itself.  A group whose files changed gets a new key and
    simply starts without notes, rather than inheriting someone else's.
    """
    joined = "|".join(sorted(str(m.path) for m in group.members))
    return hashlib.sha256(joined.encode("utf-8", "replace")).hexdigest()[:16]


def build_session(root: Path, groups: list[DuplicateGroup], notes: dict | None = None) -> dict:
    """Serialise every explicit decision across ``groups``."""
    decisions = {}
    for group in groups:
        for member in group.members:
            if member.decision is Decision.UNDECIDED:
                continue
            decisions[str(member.path)] = {
                "decision": member.decision.value,
                "size": member.file.size,
                "mtime": member.file.mtime,
            }

    kept_notes = {}
    if notes:
        live = {group_key(g) for g in groups}
        # Drop notes for groups that no longer exist, so the file cannot grow
        # forever across rescans.
        kept_notes = {k: v for k, v in notes.items() if k in live and v.strip()}

    return {
        "version": SESSION_VERSION,
        "root": str(Path(root).resolve()),
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "decision_count": len(decisions),
        "decisions": decisions,
        "notes": kept_notes,
    }


def save(
    root: Path,
    groups: list[DuplicateGroup],
    *,
    notes: dict | None = None,
    directory: Path | None = None,
) -> Path | None:
    """Write the session for ``root``.  Returns the path, or ``None`` if empty.

    With no decisions made there is nothing worth resuming, so any previous
    session file is removed rather than left behind as a misleading offer.
    """
    path = session_path(root, directory=directory)
    data = build_session(root, groups, notes=notes)

    if not data["decisions"] and not data["notes"]:
        clear(root, directory=directory)
        return None

    path.parent.mkdir(parents=True, exist_ok=True)
    # Write-then-replace so an interrupted save cannot truncate a good session.
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)
    return path


def load(root: Path, *, directory: Path | None = None) -> dict | None:
    """Read the session for ``root``, or ``None`` when there is nothing usable."""
    path = session_path(root, directory=directory)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("version") != SESSION_VERSION:
        return None
    if not isinstance(data.get("decisions"), dict):
        return None
    if not isinstance(data.get("notes"), dict):
        data["notes"] = {}
    return data


def notes_from(data: dict) -> dict:
    """Per-group notes stored alongside the decisions."""
    notes = data.get("notes")
    return dict(notes) if isinstance(notes, dict) else {}


def clear(root: Path, *, directory: Path | None = None) -> bool:
    """Delete the session file for ``root``.  Returns whether one existed."""
    path = session_path(root, directory=directory)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def apply_to_groups(groups: list[DuplicateGroup], data: dict) -> RestoreOutcome:
    """Re-apply stored decisions onto freshly scanned ``groups``.

    A file whose size or mtime no longer matches what was recorded is left
    UNDECIDED -- the decision was made about different content, so re-applying
    it would be putting words in the user's mouth.
    """
    outcome = RestoreOutcome()
    decisions = data.get("decisions") or {}
    if not decisions:
        return outcome

    seen: set[str] = set()
    for group in groups:
        for member in group.members:
            key = str(member.path)
            entry = decisions.get(key)
            if entry is None:
                continue
            seen.add(key)

            if (
                entry.get("size") != member.file.size
                or entry.get("mtime") != member.file.mtime
            ):
                outcome.skipped_changed += 1
                outcome.stale_paths.append(key)
                continue

            try:
                member.decision = Decision(entry["decision"])
            except (KeyError, ValueError):
                continue
            outcome.restored += 1

    outcome.skipped_missing = len(set(decisions) - seen)
    return outcome


def describe(data: dict) -> str:
    """One-line summary for the "resume?" prompt."""
    when = data.get("saved_at", "an earlier session")
    count = data.get("decision_count", len(data.get("decisions", {})))
    summary = f"{count} decision(s) saved at {when}"
    note_count = len(data.get("notes") or {})
    if note_count:
        summary += f", plus {note_count} note(s)"
    return summary
