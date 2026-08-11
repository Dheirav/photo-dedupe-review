"""The only module in this project that deletes anything.

Four invariants, all covered by tests:

1. Nothing is deleted unless the caller passes ``confirmed=True`` -- which only
   the Final Confirmation dialog does.
2. A group is never emptied *by accident*: unless the caller explicitly passes
   ``allow_empty_groups=True``, a group must still contain at least one file
   marked KEEP or the whole operation is refused.  The opt-in exists because
   "this whole group is junk -- bin all of it" is a legitimate thing to want;
   requiring the flag keeps it from happening through a half-finished review.
3. Deletion always goes through ``send2trash`` (Recycle Bin / Trash).  ``os.remove``
   and ``Path.unlink`` are never called here.
4. Files marked UNDECIDED are never touched.  This holds even with
   ``allow_empty_groups`` -- emptying a group still means marking every single
   member DELETE by hand.

Validation is total: if *any* group fails validation, nothing at all is deleted.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .models import Decision, DuplicateGroup


class DeletionRefused(Exception):
    """Raised when a deletion request violates one of the safety invariants."""


@dataclass
class DeletionPlan:
    """What *would* be deleted.  Building a plan never touches the filesystem."""

    paths: list[Path] = field(default_factory=list)
    total_bytes: int = 0
    group_count: int = 0
    # Groups losing every member. Carried on the plan so the confirmation
    # screen can call them out instead of burying them in the file total.
    emptied_groups: list[int] = field(default_factory=list)

    @property
    def file_count(self) -> int:
        return len(self.paths)

    @property
    def is_empty(self) -> bool:
        return not self.paths


@dataclass
class DeletionOutcome:
    """What actually happened."""

    deleted: list[Path] = field(default_factory=list)
    failed: list[tuple[Path, str]] = field(default_factory=list)
    bytes_freed: int = 0
    # Set when the user stopped a long deletion partway. Files already trashed
    # stay trashed -- they are in the Recycle Bin, and are still reported.
    cancelled: bool = False

    @property
    def success_count(self) -> int:
        return len(self.deleted)


def empties_group(group: DuplicateGroup) -> bool:
    """True when every member of ``group`` is marked DELETE.

    Callers use this to single such groups out for a separate, louder
    confirmation -- deleting a group entirely is a different decision from
    deduplicating it, and should not slip past inside a bulk total.
    """
    return bool(group.members) and len(group.decisions(Decision.DELETE)) == len(group.members)


def validate_group(group: DuplicateGroup, *, allow_empty_groups: bool = False) -> None:
    """Raise :class:`DeletionRefused` if this group cannot be deleted from.

    With ``allow_empty_groups`` the keeper requirement is lifted, so a group
    whose every member is marked DELETE is accepted.  Partially-decided groups
    are still refused: an untouched (UNDECIDED) member means the review is not
    finished, and that is never what "delete the whole group" means.
    """
    to_delete = group.decisions(Decision.DELETE)
    if not to_delete:
        return  # Nothing requested -- trivially fine.

    if allow_empty_groups and len(to_delete) == len(group.members):
        return  # Deliberate: the user marked every file in this group.

    if not group.has_keeper:
        raise DeletionRefused(
            f"Group {group.group_id}: every file would be deleted. "
            f"At least one file must be marked Keep."
        )

    if len(to_delete) == len(group.members):
        # Defensive: unreachable while has_keeper holds, but the cost of being
        # wrong here is permanent data loss, so we check the count directly too.
        raise DeletionRefused(
            f"Group {group.group_id}: refusing to delete all {len(group.members)} files."
        )


def validate_all(groups: list[DuplicateGroup], *, allow_empty_groups: bool = False) -> None:
    """Validate every group; the first failure aborts the whole request."""
    for group in groups:
        validate_group(group, allow_empty_groups=allow_empty_groups)


def build_plan(
    groups: list[DuplicateGroup], *, allow_empty_groups: bool = False
) -> DeletionPlan:
    """Collect every file marked DELETE across ``groups``, after validating."""
    validate_all(groups, allow_empty_groups=allow_empty_groups)

    plan = DeletionPlan()
    for group in groups:
        marked = group.decisions(Decision.DELETE)
        if not marked:
            continue
        plan.group_count += 1
        if empties_group(group):
            plan.emptied_groups.append(group.group_id)
        for member in marked:
            plan.paths.append(member.path)
            plan.total_bytes += member.file.size
    return plan


def execute_plan(
    plan: DeletionPlan,
    *,
    confirmed: bool = False,
    trash: callable | None = None,
    progress: Callable[[int, int, Path], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> DeletionOutcome:
    """Send every file in ``plan`` to the Recycle Bin.

    ``confirmed`` must be ``True`` -- passing it is the Final Confirmation
    dialog's job and nothing else's.  ``trash`` exists so tests can inject a
    fake; production always uses ``send2trash``.

    ``progress`` and ``should_cancel`` let a caller drive this from a worker
    thread: trashing thousands of files takes long enough that doing it inline
    would freeze the window with no way out.
    """
    if not confirmed:
        raise DeletionRefused(
            "Deletion requires explicit confirmation from the Final Confirmation dialog."
        )

    if trash is None:
        try:
            from send2trash import send2trash as trash  # noqa: N813
        except ImportError as exc:
            # Never fall back to os.remove: the promise made to the user is the
            # Recycle Bin, and silently deleting permanently would break it.
            raise DeletionRefused(
                "send2trash is not installed, so files cannot be moved to the "
                "Recycle Bin. Refusing to delete rather than deleting "
                "permanently. Install it with: pip install send2trash"
            ) from exc

    outcome = DeletionOutcome()
    total = len(plan.paths)
    for index, path in enumerate(plan.paths, start=1):
        if should_cancel is not None and should_cancel():
            outcome.cancelled = True
            break
        try:
            size = path.stat().st_size if path.exists() else 0
            trash(str(path))
            outcome.deleted.append(path)
            outcome.bytes_freed += size
        except Exception as exc:
            outcome.failed.append((path, str(exc)))
        if progress is not None:
            progress(index, total, path)
    return outcome


def delete_marked(
    groups: list[DuplicateGroup],
    *,
    confirmed: bool = False,
    trash: callable | None = None,
    allow_empty_groups: bool = False,
) -> DeletionOutcome:
    """Validate, plan, and execute in one call.  The GUI's single entry point."""
    plan = build_plan(groups, allow_empty_groups=allow_empty_groups)
    if plan.is_empty:
        return DeletionOutcome()
    return execute_plan(plan, confirmed=confirmed, trash=trash)
