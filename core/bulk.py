"""Bulk review actions -- the throughput tools for large libraries.

These exist because clicking Keep/Delete on every file across thousands of
groups is the real bottleneck in reviewing a big library.  They deliberately do
**not** weaken any safety invariant:

* Nothing here runs on its own.  Every function is called from an explicit user
  action, never from scanning or grouping.
* Every action leaves at least one file marked KEEP in each group it touches --
  except :func:`delete_group`, which exists precisely to mark a whole group and
  is never reached from a bulk-across-groups action.
* Nothing here deletes anything.  It only sets decisions, and the Final
  Confirmation dialog remains the sole route to ``send2trash``.
* Every change is returned as an undo record, so a mis-click is recoverable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .models import Decision, DuplicateGroup, GroupMember


@dataclass
class DecisionChange:
    """One member's decision moving from ``before`` to ``after``."""

    member: GroupMember
    before: Decision
    after: Decision


@dataclass
class BulkOutcome:
    """What a bulk action did, and how to undo it."""

    changes: list[DecisionChange] = field(default_factory=list)
    groups_touched: int = 0

    @property
    def kept(self) -> int:
        return sum(1 for c in self.changes if c.after is Decision.KEEP)

    @property
    def marked_for_deletion(self) -> int:
        return sum(1 for c in self.changes if c.after is Decision.DELETE)

    @property
    def bytes_marked(self) -> int:
        return sum(
            c.member.file.size for c in self.changes if c.after is Decision.DELETE
        )

    @property
    def is_empty(self) -> bool:
        return not self.changes


def undo(outcome: BulkOutcome) -> None:
    """Restore every decision an action changed, in reverse order."""
    for change in reversed(outcome.changes):
        change.member.decision = change.before


def _set(member: GroupMember, decision: Decision, outcome: BulkOutcome) -> None:
    if member.decision is decision:
        return
    outcome.changes.append(DecisionChange(member, member.decision, decision))
    member.decision = decision


def keep_one(group: DuplicateGroup, keeper: Path) -> BulkOutcome:
    """Keep ``keeper`` and mark every other member of ``group`` for deletion.

    Raises ``ValueError`` if ``keeper`` is not in the group -- refusing is
    better than silently marking every file for deletion.
    """
    outcome = BulkOutcome()
    if group.member_for(keeper) is None:
        raise ValueError(f"{keeper} is not a member of group {group.group_id}")

    for member in group.members:
        _set(member, Decision.KEEP if member.path == keeper else Decision.DELETE, outcome)

    if outcome.changes:
        outcome.groups_touched = 1
    return outcome


def apply_recommendation(group: DuplicateGroup) -> BulkOutcome:
    """Keep the recommended file, mark the rest for deletion.

    Returns an empty outcome when the group has no recommendation, rather than
    guessing at one.
    """
    if group.recommended_keep is None:
        return BulkOutcome()
    return keep_one(group, group.recommended_keep)


def apply_recommendation_to_all(
    groups: list[DuplicateGroup],
    *,
    only_undecided: bool = True,
) -> BulkOutcome:
    """Apply the recommendation across many groups at once.

    ``only_undecided`` (the default) leaves any group the user has already
    touched exactly as it is, so a bulk action can never overwrite considered
    decisions with an automatic one.
    """
    combined = BulkOutcome()
    for group in groups:
        if only_undecided and any(
            m.decision is not Decision.UNDECIDED for m in group.members
        ):
            continue
        if group.recommended_keep is None:
            continue
        outcome = apply_recommendation(group)
        if outcome.changes:
            combined.changes.extend(outcome.changes)
            combined.groups_touched += 1
    return combined


def preview_recommendation_to_all(
    groups: list[DuplicateGroup],
    *,
    only_undecided: bool = True,
) -> tuple[int, int, int]:
    """``(groups, files_to_delete, bytes)`` a bulk apply *would* affect.

    Pure inspection -- nothing is modified, so the confirmation dialog can state
    exactly what is about to happen before the user commits to it.
    """
    group_count = 0
    files = 0
    total_bytes = 0
    for group in groups:
        if only_undecided and any(
            m.decision is not Decision.UNDECIDED for m in group.members
        ):
            continue
        if group.recommended_keep is None or group.member_for(group.recommended_keep) is None:
            continue
        doomed = [m for m in group.members if m.path != group.recommended_keep]
        if not doomed:
            continue
        group_count += 1
        files += len(doomed)
        total_bytes += sum(m.file.size for m in doomed)
    return (group_count, files, total_bytes)


def delete_group(group: DuplicateGroup) -> BulkOutcome:
    """Mark *every* member of ``group`` for deletion.

    The one action here that leaves no keeper, for the case the rest of the
    tool cannot express: a group that is entirely junk (a screenshot burst, a
    thumbnail cache) where no copy is worth keeping.

    This still deletes nothing.  It only sets decisions, and
    :func:`core.deletion.build_plan` refuses the resulting group unless the
    caller opts in with ``allow_empty_groups=True`` -- so an accidental press
    cannot slip through the normal confirmation path.  Undoable like every
    other action here.
    """
    outcome = BulkOutcome()
    for member in group.members:
        _set(member, Decision.DELETE, outcome)
    if outcome.changes:
        outcome.groups_touched = 1
    return outcome


def clear_group(group: DuplicateGroup) -> BulkOutcome:
    """Reset every member of ``group`` back to undecided."""
    outcome = BulkOutcome()
    for member in group.members:
        _set(member, Decision.UNDECIDED, outcome)
    if outcome.changes:
        outcome.groups_touched = 1
    return outcome
