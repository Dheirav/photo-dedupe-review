# Changelog

Notable changes to this project. Entries record *why* a change was made, not
just what changed — the reasoning is the part that is expensive to recover
later.

The format loosely follows [Keep a Changelog](https://keepachangelog.com/).
This project is not versioned or released yet, so changes are listed under
Unreleased.

## Unreleased

### Added

- **Confidence filter and descending confidence sort.** The group list can be
  filtered to a confidence band — Certain (1.00), High (0.90 and up), Medium
  (0.70–0.90), or Low (below 0.70) — and sorted highest-first as well as
  lowest-first.

  Confidence already decided how much scrutiny a group deserved, but the only
  way to act on it was a single ascending sort. The bands partition the range
  exactly once each (lower bound inclusive, upper bound exclusive except at
  1.00), so no group falls through a gap or appears under two bands; without
  that, "I have reviewed all the low-confidence groups" would not be a true
  statement. Two ways to use it: start at Certain to clear the obvious wins
  quickly, or start at Low, which is where a false positive lives if there is
  one.

  Every row in the list now also shows its confidence, because sorting by a
  number that is only visible on hover is hard to trust.

- **Delete whole group.** A per-group action that marks every file in the
  group, keeping no copy, for groups that are entirely junk.

  This is the only path in the app that can leave zero copies of something, so
  it is gated rather than merely available: it confirms when pressed, and
  before deletion a second warning names the group numbers that will keep no
  copy. `core.deletion` still refuses a keeperless group unless the caller
  passes `allow_empty_groups=True`, and the Final Confirmation dialog drops its
  "every group keeps at least one file" reassurance (and turns red) when the
  plan empties groups — it was about to state something untrue.

  A partially-decided group is still refused even with the flag. The opt-in
  means "I decided to bin all of these", never "stop asking about a keeper", so
  an abandoned review cannot turn into a deletion.

- MIT license.

### Changed

- Removed the worked example from the pixel-verification documentation, which
  described a specific personal photo library. The mechanism and the threshold
  calibration are still documented; only the details of the library are gone.

## Earlier

The initial commit covers the tool as first built: a recursive read-only
scanner, SHA-256 exact matching with a size pre-filter, pHash + dHash
perceptual matching behind a banded LSH index, a 32×32 greyscale pixel check
confirming every perceptual match, video matching by representative frame and
duration, an SQLite hash cache keyed on `(path, size, mtime)`, session
persistence, bulk review actions with undo, and a Qt review UI that never
pre-selects a decision and only ever deletes through `send2trash` after an
explicit confirmation.

The pixel check is worth singling out: perceptual hashes describe overall
structure, so burst shots of one scene land inside the hash threshold and were
being grouped as duplicates of each other. On a real photo library that was
the dominant false positive, and a bulk action would have marked those photos
for deletion. Hashes now only propose; pixels decide.
