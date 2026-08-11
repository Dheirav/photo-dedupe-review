"""Cluster compared files into :class:`DuplicateGroup` objects via union-find.

Exact duplicates are bucketed by SHA-256, which is O(n).  Perceptual and video
comparison is pairwise, so it is restricted to plausible candidates (images with
usable hashes, videos with matching durations) to keep the cost down.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from .models import (
    Decision,
    DuplicateGroup,
    GroupMember,
    MatchKind,
    MediaFile,
    MediaKind,
)
from .similarity import (
    PHASH_THRESHOLD,
    VIDEO_FRAME_THRESHOLD,
    hamming_distance,
    is_exact_duplicate,
    is_low_detail_similar,
    is_perceptually_similar,
    is_similar_video,
    perceptual_confidence,
    pixels_agree,
    threshold_confidence,
)
from .video import durations_match


class UnionFind:
    """Minimal union-find over integer indices."""

    def __init__(self, size: int) -> None:
        self._parent = list(range(size))
        self._rank = [0] * size

    def find(self, item: int) -> int:
        while self._parent[item] != item:
            self._parent[item] = self._parent[self._parent[item]]  # path halving
            item = self._parent[item]
        return item

    def union(self, a: int, b: int) -> None:
        root_a, root_b = self.find(a), self.find(b)
        if root_a == root_b:
            return
        if self._rank[root_a] < self._rank[root_b]:
            root_a, root_b = root_b, root_a
        self._parent[root_b] = root_a
        if self._rank[root_a] == self._rank[root_b]:
            self._rank[root_a] += 1

    def clusters(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = defaultdict(list)
        for item in range(len(self._parent)):
            out[self.find(item)].append(item)
        return out


def _origin_time(media: MediaFile) -> float:
    """Best available "when did this file come into existence".

    Creation time where the platform records one, else mtime -- which any
    re-save bumps, so it is the weaker signal.
    """
    return media.created_ts or media.mtime


def recommend_keeper(files: list[MediaFile]) -> Path | None:
    """Pick the file a user would *probably* keep.

    Purely informational -- the UI renders it as a badge and nothing else reads
    it.  Ranking: highest resolution, then largest file, then oldest original,
    then path for a stable tie-break.
    """
    if not files:
        return None
    best = max(
        files,
        key=lambda f: (f.resolution, f.size, -_origin_time(f), str(f.path)),
    )
    return best.path


def explain_recommendation(best: MediaFile, files: list[MediaFile]) -> str:
    """Say *why* a file was suggested.

    A bare star tells the user nothing about whether to trust it; naming the
    attribute that won lets them disagree on the spot.  Only genuinely
    distinguishing attributes are cited -- if three files share the top
    resolution, resolution did not decide anything.
    """
    if not files:
        return ""

    reasons: list[str] = []
    top_resolution = max(f.resolution for f in files)
    if best.resolution == top_resolution and top_resolution > 0:
        if sum(1 for f in files if f.resolution == top_resolution) == 1:
            reasons.append("highest resolution")

    top_size = max(f.size for f in files)
    if best.size == top_size and not reasons:
        if sum(1 for f in files if f.size == top_size) == 1:
            reasons.append("largest file")

    if not reasons:
        oldest = min(_origin_time(f) for f in files)
        if _origin_time(best) == oldest and sum(
            1 for f in files if _origin_time(f) == oldest
        ) == 1:
            reasons.append("oldest copy")

    return ", ".join(reasons) if reasons else "first by name (all else equal)"


def _group_exact(files: list[MediaFile]) -> list[list[int]]:
    """Indices of files sharing a SHA-256, as clusters of size >= 2."""
    by_digest: dict[str, list[int]] = defaultdict(list)
    for index, media in enumerate(files):
        if media.sha256:
            by_digest[media.sha256].append(index)
    return [indices for indices in by_digest.values() if len(indices) > 1]


def _band_sizes(bits: int, bands: int) -> list[int]:
    """Split ``bits`` into ``bands`` contiguous chunks as evenly as possible."""
    base, extra = divmod(bits, bands)
    return [base + (1 if i < extra else 0) for i in range(bands)]


def _band_keys(hash_hex: str, sizes: list[int]) -> list[tuple[int, int]]:
    """``(band_index, band_value)`` for each chunk of a hex hash."""
    value = int(hash_hex, 16)
    keys: list[tuple[int, int]] = []
    offset = 0
    for index, size in enumerate(sizes):
        keys.append((index, (value >> offset) & ((1 << size) - 1)))
        offset += size
    return keys


def _phash_candidates(
    files: list[MediaFile],
    indices: list[int],
    threshold: int,
) -> set[tuple[int, int]]:
    """Candidate pairs whose pHashes *may* be within ``threshold`` bits.

    Splitting a hash into ``threshold + 1`` bands makes this lossless: two
    hashes differing in at most ``threshold`` bits cannot differ in all
    ``threshold + 1`` bands, so any true match shares at least one band exactly.
    That turns an O(n^2) sweep into a bucket lookup while returning the same
    pairs the exhaustive comparison would.
    """
    by_width: dict[int, list[int]] = defaultdict(list)
    for i in indices:
        by_width[len(files[i].phash)].append(i)

    candidates: set[tuple[int, int]] = set()
    for width, group in by_width.items():
        bits = width * 4
        bands = threshold + 1
        if bands > bits:
            # Threshold so loose that banding cannot prune -- compare everything.
            for position, i in enumerate(group):
                for j in group[position + 1:]:
                    candidates.add((i, j))
            continue

        sizes = _band_sizes(bits, bands)
        buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
        for i in group:
            for key in _band_keys(files[i].phash, sizes):
                buckets[key].append(i)

        for bucket in buckets.values():
            if len(bucket) < 2:
                continue
            for position, i in enumerate(bucket):
                for j in bucket[position + 1:]:
                    candidates.add((i, j) if i < j else (j, i))
    return candidates


def _low_detail_pairs(files: list[MediaFile], indices: list[int]) -> list[tuple[int, int, float]]:
    """Flat images matched on mean colour, as ``(i, j, confidence)``.

    These have no perceptual hash, so the banded index above cannot see them.
    Compared exhaustively rather than bucketed: colour distance does not
    partition cleanly into buckets at this tolerance, and flat images are a
    small minority of a real library.
    """
    pairs: list[tuple[int, int, float]] = []
    for position, i in enumerate(indices):
        for j in indices[position + 1:]:
            if is_exact_duplicate(files[i], files[j]):
                continue
            if is_low_detail_similar(files[i], files[j]):
                pairs.append((i, j, perceptual_confidence(files[i], files[j])))
    return pairs


def _duration_candidates(files: list[MediaFile], indices: list[int]) -> list[tuple[int, int]]:
    """Video pairs close enough in duration to be worth comparing.

    Sorting by duration means each video only meets the ones inside its
    tolerance window instead of the whole library.
    """
    ordered = sorted(indices, key=lambda i: files[i].duration or 0.0)
    pairs: list[tuple[int, int]] = []
    for position, i in enumerate(ordered):
        for j in ordered[position + 1:]:
            if not durations_match(files[i].duration, files[j].duration):
                break  # Everything further along is longer still.
            pairs.append((i, j) if i < j else (j, i))
    return pairs


def _pairwise_similar(
    files: list[MediaFile], should_cancel=None, verify_pixels: bool = True
) -> list[tuple[int, int, MatchKind, float]]:
    """Every similar (non-exact) pair, as ``(i, j, kind, score)``."""
    images = [i for i, f in enumerate(files) if f.kind is MediaKind.IMAGE and f.phash and f.dhash]
    videos = [i for i, f in enumerate(files) if f.kind is MediaKind.VIDEO and f.phash]
    flat = [
        i for i, f in enumerate(files)
        if f.kind is MediaKind.IMAGE and f.is_low_detail and f.avg_color is not None
    ]

    pairs: list[tuple[int, int, MatchKind, float]] = []

    for i, j, confidence in _low_detail_pairs(files, flat):
        pairs.append((i, j, MatchKind.PERCEPTUAL, confidence))

    for count, (i, j) in enumerate(_phash_candidates(files, images, PHASH_THRESHOLD)):
        if count % 512 == 0 and should_cancel is not None and should_cancel():
            return pairs
        # Byte-identical files are of course also perceptually identical.
        # Skipping them here keeps the stronger EXACT classification and
        # saves the comparison.
        if is_exact_duplicate(files[i], files[j]):
            continue
        if not is_perceptually_similar(files[i], files[j]):
            continue
        # Hashes only propose; pixels decide. Without this, burst shots of one
        # scene are grouped as duplicates of each other.
        if verify_pixels and not pixels_agree(files[i], files[j]):
            continue
        pairs.append((i, j, MatchKind.PERCEPTUAL, perceptual_confidence(files[i], files[j])))

    for count, (i, j) in enumerate(_duration_candidates(files, videos)):
        if count % 512 == 0 and should_cancel is not None and should_cancel():
            return pairs
        if is_exact_duplicate(files[i], files[j]):
            continue
        if is_similar_video(files[i], files[j]):
            pairs.append((
                i, j, MatchKind.VIDEO_FRAME,
                threshold_confidence(
                    hamming_distance(files[i].phash, files[j].phash), VIDEO_FRAME_THRESHOLD
                ),
            ))

    return pairs


def build_groups(
    files: list[MediaFile], *, should_cancel=None, verify_pixels: bool = True
) -> list[DuplicateGroup]:
    """Cluster ``files`` into duplicate groups.

    Every member starts at :attr:`Decision.UNDECIDED`; this function must never
    pre-select a Keep or a Delete.
    """
    usable = [f for f in files if f.error is None]
    if len(usable) < 2:
        return []

    union = UnionFind(len(usable))
    kinds: dict[tuple[int, int], MatchKind] = {}
    scores: dict[tuple[int, int], float] = {}

    for cluster in _group_exact(usable):
        first = cluster[0]
        for other in cluster[1:]:
            union.union(first, other)
            kinds[(first, other)] = MatchKind.EXACT
            scores[(first, other)] = 1.0

    for i, j, kind, score in _pairwise_similar(
        usable, should_cancel=should_cancel, verify_pixels=verify_pixels
    ):
        union.union(i, j)
        if kinds.get((i, j)) is MatchKind.EXACT:
            continue  # Exact evidence outranks a weaker perceptual link.
        kinds[(i, j)] = kind
        scores[(i, j)] = score

    groups: list[DuplicateGroup] = []
    for indices in union.clusters().values():
        if len(indices) < 2:
            continue
        members_files = [usable[i] for i in sorted(indices)]
        index_set = set(indices)

        relevant = [
            (kind, scores[pair])
            for pair, kind in kinds.items()
            if pair[0] in index_set and pair[1] in index_set
        ]
        # A group is "exact" only when every link in it is exact; one perceptual
        # link makes the whole cluster a similarity match.
        if relevant and all(kind is MatchKind.EXACT for kind, _ in relevant):
            match_kind = MatchKind.EXACT
            confidence = 1.0
        elif relevant:
            non_exact = [(k, s) for k, s in relevant if k is not MatchKind.EXACT]
            match_kind = non_exact[0][0] if non_exact else MatchKind.PERCEPTUAL
            confidence = min(s for _, s in non_exact) if non_exact else 1.0
        else:
            match_kind = MatchKind.PERCEPTUAL
            confidence = 0.0

        keeper = recommend_keeper(members_files)
        best = next((f for f in members_files if f.path == keeper), None)
        groups.append(
            DuplicateGroup(
                group_id=len(groups) + 1,
                members=[GroupMember(file=f, decision=Decision.UNDECIDED) for f in members_files],
                match_kind=match_kind,
                confidence=round(confidence, 3),
                recommended_keep=keeper,
                recommendation_reason=(
                    explain_recommendation(best, members_files) if best else ""
                ),
            )
        )

    # Biggest reclaimable groups first -- that is where review time pays off.
    groups.sort(key=lambda g: (-sum(f.size for f in g.files), str(g.files[0].path)))
    for position, group in enumerate(groups, start=1):
        group.group_id = position
    return groups
