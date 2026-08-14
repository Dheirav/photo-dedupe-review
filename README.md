# Media Duplicate Review Tool

A desktop app that recursively scans a folder for duplicate and visually
similar photos/videos, groups them for **manual** review, and only ever
deletes a file (to the Recycle Bin/Trash) after you explicitly mark it and
confirm. It never picks a file to keep or auto-deletes anything.

## Screenshots

Reviewing a scan: seven duplicate groups found across three folders, with the
selected group's files listed full-size for a keep/delete decision.

![Main review window](docs/screenshots/main-window.png)

Side-by-side comparison, for the cases where the two files are similar but not
identical. Zoom and pan stay synchronised across panes.

![Side-by-side comparison](docs/screenshots/compare.png)

## Quick start

### Windows

```bat
setup.bat          :: creates .venv-win and installs everything
run.bat            :: launches the app
```

`setup.ps1` does the real work if you prefer PowerShell
(`.\setup.ps1 -Python "C:\Python312\python.exe"` to pick an interpreter).
Python 3.10+ is required.

**A virtual environment cannot be shared between Windows and Linux/WSL.** It
contains platform-specific executables (`Scripts\python.exe` vs `bin/python`)
and compiled extension modules (`.pyd` vs `.so`), so each OS needs its own.
That is why the Windows environment is `.venv-win` and the Linux one is
`.venv` -- both can sit in the same working copy without clashing.

If you keep the project inside WSL and open it from Windows over
`\\wsl.localhost\...`, expect every scan to be slow: that path goes through a
network filesystem layer. For scanning Windows photo folders, put the project
on a Windows drive (e.g. `C:\Code\File_DeDupe`) and use `setup.bat` there.

### Linux / macOS

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

1. **Select Folder…** → pick the directory to scan.
2. **Scan** → runs in the background; the UI stays responsive and the scan
   can be cancelled at any time.
3. Review each duplicate group in the center panel. Every file starts
   unselected — you must click **Keep** or **Delete** for each one. A
   "★ Recommended to keep" badge is shown next to one file per group, but
   it's informational only. You can also use the **Input Settings…** button
   in the bottom bar to customize keyboard and mouse shortcuts.
4. **Review Summary** → shows totals and every file queued for deletion,
   and lets you go back and change any decision.
5. **Final Confirmation** → states exactly how many files and how much
   space, and that files go to the Recycle Bin, not permanent deletion.
   Only clicking **Proceed** here calls `send2trash`.

A JSON report and an append-only deletion log are written to
`~/.media_dup_review/`.

## Architecture

```
core/           - pure Python, no Qt, fully unit-testable
  models.py       data classes: MediaFile, DuplicateGroup, Decision, ...
  scanner.py      recursive read-only directory walk + metadata/EXIF
  hasher.py       SHA-256 (exact) + pHash/dHash (perceptual), images
  video.py        representative-frame extraction + hashing for video
  similarity.py   Hamming distance / cosine similarity scoring + thresholds
  grouping.py     union-find clustering into DuplicateGroups + recommendations
  cache.py        SQLite cache keyed on (path, size, mtime) — skips re-hashing
                   unchanged files on repeat scans
  pipeline.py     scan orchestration: scanner → cache → hasher → video →
                   grouping, with progress + cancellation callbacks
  bulk.py         batch review actions (keep-one, apply-recommendation) with
                   undo records; sets decisions, never deletes
  session.py      persists decisions so an interrupted review can be resumed
  deletion.py     the ONLY module that deletes anything; validates that every
                  group still has ≥1 file kept, requires an explicit
                  `confirmed=True`, and always goes through send2trash
  report.py       JSON/text scan report + append-only deletion log

gui/            - PySide6, thin — delegates all logic to core/
  worker.py       QThread wrapper so scanning never blocks the UI
  main_window.py  left/center/right panels, filters, search, navigation
  group_viewer.py per-file review cards (thumbnail, metadata, Keep/Delete)
  dialogs.py      Review Summary + Final Confirmation + Input Settings
  input_config.py persisted keyboard/mouse bindings (no Qt import)
  thumbnails.py   off-thread thumbnail decoding + on-disk thumbnail cache
  compare_view.py side-by-side panes with synchronised zoom and pan

main.py         - entry point
setup.ps1       - Windows environment setup (.venv-win)
setup.bat       - double-clickable wrapper around setup.ps1
run.bat         - launches the app using the Windows environment
tests/          - pytest unit tests for every core/ module
```

Run the tests with:

```bash
pytest -q
```

The suite degrades gracefully when optional pieces are missing: the video
tests skip without OpenCV, and the Qt smoke tests skip without PySide6. The
`core/` tests need only Pillow, imagehash, and send2trash. The Qt tests run
headless under the `offscreen` platform plugin — no display required.

## Performance

Scanning 865 synthetic photos (43 MB of 1600x1200 JPEGs, 5% exact duplicates and
3% resized near-duplicates), measured on both platforms:

| | serial | parallel (default) |
|---|---|---|
| Linux / WSL | 11.1 s | **3.1 s** |
| Windows | 18.0 s | **3.0 s** |

A re-scan of unchanged files takes ~0.2 s, because the cache is keyed on
`(path, size, mtime)`.

Four things do the work, and none of them change which duplicates are found:

- **One decode per image.** Average colour, the detail gate and both perceptual
  hashes all come from a single decode; JPEGs are decoded at reduced scale via
  `Image.draft`, since the hashes only ever look at a 32x32 thumbnail.
- **A size pre-filter.** SHA-256 only runs on files whose size collides with
  another file. A uniquely sized file cannot be an exact duplicate of anything,
  so reading its bytes would be wasted I/O.
- **A banded pHash index** instead of comparing every image against every other.
  Splitting a hash into `threshold + 1` bands makes this lossless: two hashes
  differing in at most `threshold` bits cannot differ in all of them, so any
  real match shares at least one band exactly. `tests/test_indexing.py` holds
  the index against the exhaustive comparison it replaced.
- **A thread pool** over the hashing stages. Pillow and hashlib both release the
  GIL around their heavy work, so threads parallelise without the pickling cost
  of processes.

Tune the thread count under **Input Settings… → Scan performance**. The default
adapts to the CPU; raise it for a fast SSD, lower it for a network drive or if
scanning makes the machine sluggish. On the corpus above, anything from 4
threads up performed the same -- the workload saturates quickly.

Because `Image.draft` and EXIF orientation change the pixels the hashes see,
cached hashes carry a `HASH_VERSION`. Rows written by an older version are
recomputed rather than compared against new ones, and a cache file from an
older release is migrated in place rather than failing.

Both caches are bounded. The hash cache drops rows for files that no longer
exist, at most once a day — pruning stats every row, so doing it per scan would
undo the point of a cache. The thumbnail cache is trimmed to 500 MB, oldest
first; thumbnails are pure derived data, so dropping them costs only the time
to regenerate.

## Detection methods implemented

- **Exact duplicates**: SHA-256 file hash.
- **Similar images**: pHash + dHash (via `imagehash`), compared by Hamming
  distance. Both must agree before two images are called similar — pHash
  alone pairs up unrelated images with similar frequency content.
  EXIF orientation is applied before hashing, so a phone photo and a copy that
  has been physically rotated to match are recognised as the same picture
  rather than hashing completely differently.
- **Videos**: representative middle-frame hash, gated by duration match
  (within 5%), combined with the same Hamming-distance comparison.

**Hashes propose, pixels decide.** Any pair that passes the perceptual test is
then compared as actual pixels — a 32×32 greyscale thumbnail, RMS difference
under 3.5. Perceptual hashes describe overall structure, so two different shots
of the same scene land well inside the hash threshold; this is the burst-photo
problem, and it is the dominant false positive in a real phone library.

Without it, most perceptual "duplicates" on a phone library are different
photographs of one moment — which matters because a bulk action would then mark
them for deletion. The threshold sits in the gap between the two populations:
re-encoded copies of a single photo score around 1, different shots of the same
scene start around 4.5. The check only runs on pairs the hashes already
matched, so it costs a couple of decodes per candidate, not per file.

**Not implemented**: CLIP/DINoV2 embedding-based "visually similar" search.
`core/similarity.py` and `core/grouping.py` already have the hooks for it
(`MediaFile.embedding`, `is_embedding_similar`, `MatchKind.EMBEDDING`) — you
can wire in `open_clip_torch` there without touching anything else, but
those model weights aren't fetchable from this environment's network
allowlist, so the hooks are unused rather than fake. HEIC support is
likewise auto-enabled only if `pillow-heif` is installed.

## Low-detail images

Flat-colour and near-blank files (blank scans, solid backgrounds) are the
classic perceptual-hash false positive: every blank page hashes to roughly the
same value. They are detected by a cheap detail gate during hashing, which also
skips the more expensive pHash work on them.

They are then matched **by mean colour** rather than by hash, so two scans of
the same blank page are still found as duplicates. Two guards keep this honest:
both sides must be flat (a photograph that happens to share a mean colour with a
blank page never matches one), and the colours must be within a tight tolerance.
Exact duplicates are still caught by SHA-256 regardless.

Confidence numbers are scaled against each detector's threshold rather than the
full hash width, so a match sitting exactly on the limit reads as `0.5` rather
than a misleading `0.875`. Sorting by confidence therefore surfaces the groups
genuinely worth a second look.

## Which file is recommended

The ★ badge names the reason it was chosen — "highest resolution", "largest
file", "oldest copy", or an honest "first by name (all else equal)" when nothing
distinguishes the files. Creation time is preferred over modification time where
the platform records it, since any re-save bumps mtime. Videos are probed for
dimensions and duration during the scan, so a 4K original is not mistaken for a
downscaled copy.

The recommendation remains informational: nothing acts on it unless you press
the button.

## Reviewing a large library

Everything below exists because clicking Keep/Delete on every file across
thousands of groups is the real bottleneck. None of it weakens the safety
model: nothing is ever pre-selected, no bulk action across groups ever leaves a
group without a keeper, and the Final Confirmation dialog remains the only
route to `send2trash`.

- **Resume an interrupted review.** Decisions are saved to
  `~/.media_dup_review/sessions/` as you make them. Re-scan the same folder and
  the app offers to restore them. A file that changed since the decision was
  made comes back *undecided* rather than carrying a stale judgement, and only
  explicit decisions are ever stored — UNDECIDED is never written, so restoring
  cannot invent a choice you did not make.
- **Keep ★ recommended, delete rest** — one action per group, or
  **Apply ★ to all undecided** for every group you have not touched yet. The
  bulk version states exactly how many files and how much space before it does
  anything, skips groups you have already reviewed, and is undoable.
- **Press 1–9** to keep that numbered file and mark the group's others for
  deletion — the fastest path when the right copy is obvious.
- **Delete whole group…** marks every file in the current group, keeping no
  copy, for when the whole group is junk. It asks before marking, warns again
  before deleting with the affected group numbers listed, and is undoable. It
  is per-group only — no bulk action can empty a group.
- **Undo** (`Ctrl+Z`) reverts the last decision, group action or bulk apply,
  up to 200 steps.
- **Compare side by side** (`C`) opens every file in the group at full size
  with synchronised zoom and pan, for when the thumbnails are not enough.
- **Jump to next undecided** (`U`) skips over anything already settled.
- **Sort and filter**: order groups by wasted space, file count, or confidence
  in either direction, and separate groups whose files sit in one folder
  (usually quick calls) from those spanning folders (usually need thought).
- **Filter by confidence band** — Certain (1.00), High (0.90 and up), Medium
  (0.70–0.90), or Low (below 0.70). The bands partition cleanly, so "I have
  been through all the low-confidence groups" means what it says. Two ways to
  use it: start at Certain to clear the obvious wins fast, or start at Low,
  which is where a false positive lives if there is one. Every row shows its
  confidence, so sorting by it is legible without hovering.
- **Progress readout**: which group you are on, how many are reviewed, and how
  much space is marked so far.
- **Thumbnails load off the GUI thread** and are cached on disk, so navigating
  stays responsive and a second pass is near-instant.
- **The focused file is visibly marked** with an accent border, so `K`/`D`
  always land somewhere you can see. `↑`/`↓` move between files in the group,
  and clicking a card moves the keyboard cursor to it.
- **Deletion runs on a worker** with a progress dialog and a Stop button.
  Trashing thousands of files would otherwise freeze the window — which looks
  like a crash at the exact moment the user is most anxious. Stopping leaves
  every remaining file untouched; files already moved stay in the Recycle Bin
  and are reported.

## Keyboard review flow

- Open **Input Settings…** from the bottom bar to change the shortcut keys
  for Keep, Delete, Next Group, Previous Group, and Skip Group, plus the
  mouse gestures used on review cards.
- Auto-advance is enabled by default: once every file in the current group
  has a decision, the app moves to the next group automatically.
- The defaults are single keys, because a modifier on every decision is real
  effort across thousands of files: `K` Keep, `D` Delete, `→` / `←` next and
  previous group, `S` Skip, `R` apply the recommendation, `U` next undecided,
  `C` compare, `Ctrl+Z` undo, and `1`–`9` to keep that numbered file.
- Single-key shortcuts are suppressed while a text field has focus, so typing
  in the search box never triggers a decision.
- Settings files are versioned. Upgrading from the old `Ctrl+K`/`Ctrl+D`
  defaults moves any binding you never changed onto the new single keys, while
  anything you deliberately rebound is preserved.
- The default mouse gestures are left click for Keep, right click for
  Delete, double click for Next, middle click for Previous, and
  Shift+Left click for Skip.
- Bindings are saved to `~/.media_dup_review/input_settings.json`; a corrupt
  or partial file falls back to the defaults rather than failing to start.

## Safety invariants (enforced in `core/deletion.py`, covered by tests)

- No file is ever pre-selected as Keep or Delete.
- A group cannot be deleted from unless it still has at least one file
  marked Keep. Undecided does **not** count as kept.
- The one exception is deliberate and explicit: **Delete whole group** marks
  every file in a group, and deletion then requires `allow_empty_groups=True`
  plus a second warning naming the groups that will keep no copy. A group with
  an *undecided* member is still refused even with the flag — the opt-in means
  "I decided to bin all of these", never "don't ask about a keeper".
- If any group fails validation, the entire batch is refused — nothing is
  deleted.
- Deletion requires an explicit `confirmed=True` from the Final
  Confirmation dialog — nothing else can trigger it.
- Deletion always goes through `send2trash` (Recycle Bin/Trash), never
  `os.remove`.
- Scanning is read-only; corrupted/unreadable files are recorded with an
  error and skipped, never crash the scan.

## Changes

See [CHANGELOG.md](CHANGELOG.md), which records why each change was made, not
only what changed.

## License

MIT — see [LICENSE](LICENSE).
