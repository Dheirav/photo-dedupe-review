"""Data classes shared across the whole application.

Nothing in this module touches the filesystem or Qt; it is pure data so the
rest of ``core/`` stays unit-testable and the GUI stays thin.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class MediaKind(enum.Enum):
    """Broad category of a scanned file."""

    IMAGE = "image"
    VIDEO = "video"
    OTHER = "other"


class MatchKind(enum.Enum):
    """Why two files ended up in the same group.

    ``EMBEDDING`` is declared but never produced today -- see the note in the
    README about CLIP/DINoV2 weights not being fetchable here.  The hook is
    kept so ``similarity``/``grouping`` do not need restructuring later.
    """

    EXACT = "exact"
    PERCEPTUAL = "perceptual"
    VIDEO_FRAME = "video_frame"
    EMBEDDING = "embedding"


class Decision(enum.Enum):
    """The user's choice for a single file.

    Every file starts at ``UNDECIDED``.  Nothing in the codebase may default a
    file to ``KEEP`` or ``DELETE``; that is a safety invariant enforced by
    ``core.deletion`` and covered by tests.
    """

    UNDECIDED = "undecided"
    KEEP = "keep"
    DELETE = "delete"


@dataclass
class MediaFile:
    """One file found by the scanner, plus whatever we managed to read."""

    path: Path
    size: int
    mtime: float
    # Creation time where the platform records one (st_birthtime), else ctime.
    # A better "which is the original" signal than mtime, which any re-save
    # bumps.
    created_ts: float = 0.0
    kind: MediaKind = MediaKind.OTHER

    # Populated lazily by core.hasher / core.video.
    sha256: str | None = None
    phash: str | None = None
    dhash: str | None = None
    avg_color: tuple[int, int, int] | None = None
    is_low_detail: bool = False

    # Media properties, best-effort.
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    exif: dict[str, Any] = field(default_factory=dict)

    # Unused hook for embedding-based similarity (see MatchKind.EMBEDDING).
    embedding: list[float] | None = None

    # Set when the file could not be read; the scan continues regardless.
    error: str | None = None

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def resolution(self) -> int:
        """Pixel count, or 0 when dimensions are unknown."""
        if self.width and self.height:
            return self.width * self.height
        return 0

    def cache_key(self) -> tuple[str, int, float]:
        """Identity used by ``core.cache`` to skip re-hashing unchanged files."""
        return (str(self.path), self.size, self.mtime)


@dataclass
class GroupMember:
    """A file inside a duplicate group, together with the user's decision."""

    file: MediaFile
    decision: Decision = Decision.UNDECIDED
    similarity: float = 1.0

    @property
    def path(self) -> Path:
        return self.file.path


@dataclass
class DuplicateGroup:
    """A cluster of files that the detector believes are duplicates."""

    group_id: int
    members: list[GroupMember]
    match_kind: MatchKind = MatchKind.EXACT
    confidence: float = 1.0
    # Informational only.  The UI shows a badge; nothing acts on this value.
    recommended_keep: Path | None = None
    # Why that file was suggested, in words -- a bare star tells the user
    # nothing about whether to trust it.
    recommendation_reason: str = ""

    def __len__(self) -> int:
        return len(self.members)

    @property
    def files(self) -> list[MediaFile]:
        return [m.file for m in self.members]

    def member_for(self, path: Path) -> GroupMember | None:
        for member in self.members:
            if member.path == path:
                return member
        return None

    def decisions(self, decision: Decision) -> list[GroupMember]:
        return [m for m in self.members if m.decision == decision]

    @property
    def is_fully_decided(self) -> bool:
        return all(m.decision is not Decision.UNDECIDED for m in self.members)

    @property
    def has_keeper(self) -> bool:
        """True when at least one member is explicitly marked Keep."""
        return any(m.decision is Decision.KEEP for m in self.members)

    @property
    def reclaimable_bytes(self) -> int:
        return sum(m.file.size for m in self.decisions(Decision.DELETE))


@dataclass
class ScanResult:
    """Everything a completed (or cancelled) scan produced."""

    root: Path
    groups: list[DuplicateGroup] = field(default_factory=list)
    scanned_files: int = 0
    skipped_files: int = 0
    errors: list[tuple[Path, str]] = field(default_factory=list)
    duration_seconds: float = 0.0
    cancelled: bool = False

    @property
    def duplicate_file_count(self) -> int:
        return sum(len(g) for g in self.groups)

    @property
    def total_group_bytes(self) -> int:
        return sum(f.size for g in self.groups for f in g.files)
