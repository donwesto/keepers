"""Duplicate detection (spec section 8).

Purely informational: this module only ever reads hashes already stored on Photo
rows (computed during scanning) and writes duplicate_status/duplicate_group_id/
duplicate_group_size back to those same rows. It never touches a source file and
never deletes anything -- "Never delete duplicates automatically."

Two kinds of grouping:
- EXACT_DUPLICATE: photos sharing an identical sha256 (byte-identical files).
- POSSIBLE_VISUAL_DUPLICATE: photos whose perceptual hashes are within
  config.duplicate_hamming_threshold bits of each other (e.g. a re-saved or
  resized copy of the same photo), found via banding/LSH rather than a full
  O(n^2) pairwise comparison so this stays fast at tens of thousands of photos.
- BW_COLOUR_DUPLICATE: a black-and-white and a colour version of the same photo,
  compared with colour-independent hashes (app/scanner/hashing.py) within
  config.bw_duplicate_hamming_threshold. Only ever pairs a B&W with a colour
  photo; two colour (or two B&W) photos are a visual duplicate as before.

A photo's own badge shows one status (exact > visual > bw), but it keeps its visual
and bw group membership (visual_group_id, bw_group_id) so "show this group" finds
all of them.

Only the library counts (photos in connected source folders, when scope_roots is
given), only files that still exist, and never a pair the user marked as "not a
duplicate" (tag_decisions). Everything else is reset to UNIQUE, so a tag whose
twin was deleted or left the library disappears on the next run.
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

import imagehash
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.crud import dismissed_duplicates, photo_in_library, photo_is_present
from app.config import RAW_EXTENSIONS
from app.db.models import Photo
from app.scanner.hashing import colour_signals, parse_mono_hashes

logger = logging.getLogger("keepers.app")

_PHASH_HEX_LENGTH = 16  # imagehash.phash() default is an 8x8 = 64-bit hash -> 16 hex chars
_NUM_BANDS = 4
_BAND_WIDTH = _PHASH_HEX_LENGTH // _NUM_BANDS
# Defensive cap: if a single band bucket somehow collects an enormous number of
# candidates (e.g. thousands of near-blank images), skip exhaustive pairwise
# comparison within it rather than let one pathological bucket blow up runtime.
_MAX_BUCKET_FOR_PAIRWISE = 500


@dataclass
class DuplicateDetectionSummary:
    photos_considered: int
    exact_duplicate_photos: int
    exact_duplicate_groups: int
    visual_duplicate_photos: int
    visual_duplicate_groups: int
    bw_duplicate_photos: int = 0
    bw_duplicate_groups: int = 0


class _UnionFind:
    def __init__(self) -> None:
        self._parent: dict[int, int] = {}

    def find(self, x: int) -> int:
        self._parent.setdefault(x, x)
        while self._parent[x] != x:
            self._parent[x] = self._parent[self._parent[x]]
            x = self._parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[ra] = rb


def refresh_group_after_removal(session: Session, group_id: str | None) -> None:
    """Call right after a photo that belonged to `group_id` is deleted, so its
    surviving group-mates stop pointing at a duplicate that no longer exists.

    This is deliberately cheap and local -- it only touches this one group's
    remaining members, not a full recompute of the whole library. If the
    group now has fewer than 2 non-deleted members, "duplicate" no longer
    means anything for it, so they revert to UNIQUE.
    """
    if group_id is None:
        return
    if group_id.startswith("bw:"):
        _refresh_bw_group(session, group_id)
        return
    members = session.execute(
        select(Photo).where(Photo.duplicate_group_id == group_id, photo_is_present())
    ).scalars().all()
    if len(members) < 2:
        for photo in members:
            photo.duplicate_status = "UNIQUE"
            photo.duplicate_group_id = None
            photo.duplicate_group_size = 1
    else:
        for photo in members:
            photo.duplicate_group_size = len(members)


def _refresh_bw_group(session: Session, group_id: str) -> None:
    members = session.execute(
        select(Photo).where(Photo.bw_group_id == group_id, photo_is_present())
    ).scalars().all()
    # Still a B&W/colour group only while it has both kinds.
    keep = len({m.is_greyscale for m in members}) == 2
    for photo in members:
        if keep:
            photo.bw_group_size = len(members)
        else:
            photo.bw_group_id = None
            photo.bw_group_size = None
        if photo.duplicate_group_id == group_id:
            if keep:
                photo.duplicate_group_size = len(members)
            else:
                photo.duplicate_status = "UNIQUE"
                photo.duplicate_group_id = None
                photo.duplicate_group_size = 1


def fill_colour_signals(session: Session, scope_roots: list[str] | None = None) -> int:
    """Computes is_greyscale/mono_hashes from the cached thumbnail for photos scanned
    before those existed (only reads the thumbnail). Returns how many were filled."""
    rows = session.execute(
        select(Photo).where(
            Photo.scan_status == "ANALYZED", photo_in_library(scope_roots),
            Photo.mono_hashes.is_(None), Photo.thumbnail_path.is_not(None),
        )
    ).scalars().all()
    filled = 0
    for photo in rows:
        try:
            with Image.open(photo.thumbnail_path) as thumb:
                photo.is_greyscale, photo.mono_hashes = colour_signals(thumb)
            filled += 1
        except Exception as exc:  # noqa: BLE001 - a missing/broken thumbnail just means no B&W check
            logger.debug("No colour signals for photo %s: %s", photo.id, exc)
    if filled:
        logger.info("Duplicate detection: read colour signals of %d photo(s) from their thumbnails", filled)
    return filled


def update_raw_pairs(session: Session, scope_roots: list[str] | None = None) -> set[frozenset[str]]:
    """Marks RAW + JPEG (or other non-RAW) files of the same shot -- same folder, same
    name -- with a shared raw_pair_id ("pair:<lowest id>"), and returns their content
    hashes as pairs that must not count as duplicates of each other."""
    rows = session.execute(
        select(Photo.id, Photo.sha256, Photo.directory, Photo.filename, Photo.raw_pair_id).where(
            Photo.scan_status == "ANALYZED", photo_in_library(scope_roots)
        )
    ).all()
    shots: dict[tuple[str, str], list[tuple]] = defaultdict(list)
    for row in rows:
        stem, ext = os.path.splitext(row[3])
        shots[(row[2], stem.lower())].append((*row, ext.lower() in RAW_EXTENSIONS))
    wanted: dict[int, str] = {}
    same_shot: set[frozenset[str]] = set()
    for members in shots.values():
        if len(members) < 2 or len({is_raw for *_rest, is_raw in members}) < 2:
            continue  # a pair needs a RAW and a non-RAW file
        pair_id = f"pair:{min(m[0] for m in members)}"
        for m in members:
            wanted[m[0]] = pair_id
        same_shot.update(frozenset((a[1], b[1])) for a in members for b in members if a[1] != b[1])
    for photo_id, _sha, _dir, _name, current, _raw in (m for ms in shots.values() for m in ms):
        if current != wanted.get(photo_id):
            session.get(Photo, photo_id).raw_pair_id = wanted.get(photo_id)
    return same_shot


def detect_duplicates(
    session: Session,
    hamming_threshold: int,
    scope_roots: list[str] | None = None,
    file_exists: Callable[[str], bool] = os.path.exists,
    bw_hamming_threshold: int = 8,
) -> DuplicateDetectionSummary:
    fill_colour_signals(session, scope_roots)
    candidates_rows = session.execute(
        select(Photo.id, Photo.sha256, Photo.perceptual_hash, Photo.path, Photo.is_greyscale, Photo.mono_hashes).where(
            Photo.scan_status == "ANALYZED", photo_in_library(scope_roots)
        )
    ).all()
    exact_dismissed, pairs_dismissed = dismissed_duplicates(session)
    # A RAW file and the camera's JPEG of the same shot are one photo, not duplicates.
    pairs_dismissed = pairs_dismissed | update_raw_pairs(session, scope_roots)

    # Group, then make sure every grouped photo's file still exists; drop any that
    # don't and group again (a deleted twin must not keep the other one tagged).
    # Only grouped photos are checked, so this stays cheap on a slow drive.
    path_by_id = {row[0]: row[3] for row in candidates_rows}
    photos = [(pid, sha, phash, grey, mono) for pid, sha, phash, _path, grey, mono in candidates_rows]
    while True:
        groups, visual_groups, bw_groups, group_sizes, exact_group_count, visual_group_count, bw_group_count = _group(
            photos, hamming_threshold, exact_dismissed, pairs_dismissed, bw_hamming_threshold
        )
        gone = {pid for pid in groups if not file_exists(path_by_id[pid])}
        if not gone:
            break
        photos = [row for row in photos if row[0] not in gone]

    # --- Write results back: grouped photos get their group, everyone else UNIQUE ---
    stale = session.execute(
        select(Photo).where(
            photo_is_present(),
            (Photo.duplicate_status != "UNIQUE") | Photo.visual_group_id.is_not(None) | Photo.bw_group_id.is_not(None),
        )
    ).scalars().all()
    grouped_rows = session.execute(select(Photo).where(Photo.id.in_(list(groups)))).scalars().all() if groups else []
    for photo in {p.id: p for p in list(stale) + list(grouped_rows)}.values():
        if photo.id in groups:
            status, group_id = groups[photo.id]
            photo.duplicate_status = status
            photo.duplicate_group_id = group_id
            photo.duplicate_group_size = group_sizes[group_id]
        else:
            photo.duplicate_status = "UNIQUE"
            photo.duplicate_group_id = None
            photo.duplicate_group_size = 1
        photo.visual_group_id = visual_groups.get(photo.id)
        photo.bw_group_id = bw_groups.get(photo.id)
        photo.bw_group_size = group_sizes[photo.bw_group_id] if photo.bw_group_id else None

    exact_photo_count = sum(1 for status, _gid in groups.values() if status == "EXACT_DUPLICATE")
    visual_photo_count = sum(1 for status, _gid in groups.values() if status == "POSSIBLE_VISUAL_DUPLICATE")
    bw_photo_count = sum(1 for status, _gid in groups.values() if status == "BW_COLOUR_DUPLICATE")

    return DuplicateDetectionSummary(
        photos_considered=len(photos),
        exact_duplicate_photos=exact_photo_count,
        exact_duplicate_groups=exact_group_count,
        visual_duplicate_photos=visual_photo_count,
        visual_duplicate_groups=visual_group_count,
        bw_duplicate_photos=bw_photo_count,
        bw_duplicate_groups=bw_group_count,
    )


def _group(photos, hamming_threshold, exact_dismissed, pairs_dismissed, bw_hamming_threshold=8):
    """(groups, visual_groups, bw_groups, group_sizes, exact_group_count,
    visual_group_count, bw_group_count) for these (id, sha256, perceptual_hash,
    is_greyscale, mono_hashes) rows. visual_groups/bw_groups map every member of such
    a group to it, including members whose displayed status is another one."""

    # Start clean: every recompute is a full recompute, so photos that were part of
    # a group last time but no longer are (e.g. the other copy got deleted) don't
    # get stuck flagged as a duplicate of nothing.
    groups: dict[int, tuple[str, str]] = {}  # photo_id -> (status, group_id)

    # --- Exact duplicates: group by sha256 ---
    by_sha256: dict[str, list[int]] = defaultdict(list)
    sha_by_id = {}
    grey_by_id = {}
    for photo_id, sha256, _phash, grey, _mono in photos:
        grey_by_id[photo_id] = grey
        sha_by_id[photo_id] = sha256
        if sha256 and sha256 not in exact_dismissed:  # "keeping these copies is intended"
            by_sha256[sha256].append(photo_id)

    exact_group_count = 0
    for sha256, ids in by_sha256.items():
        if len(ids) > 1:
            exact_group_count += 1
            group_id = f"exact:{sha256}"
            for pid in ids:
                groups[pid] = ("EXACT_DUPLICATE", group_id)

    # --- Visual near-duplicates: band the perceptual hash, union-find within buckets ---
    # Deliberately includes photos already marked EXACT_DUPLICATE: an exact-dup pair
    # can *also* have a separate near-duplicate relationship with a third photo (e.g.
    # a byte-identical copy of a photo, plus a separately re-compressed version of
    # the same shot) and that relationship would otherwise never surface. Precedence
    # between the two statuses is only applied afterwards, per-photo, when writing
    # the final result -- EXACT_DUPLICATE always wins for a given photo's own status.
    candidates = [(pid, phash) for pid, _sha256, phash, _grey, _mono in photos if phash]
    buckets: dict[tuple[int, str], list[int]] = defaultdict(list)
    for pid, phash in candidates:
        padded = phash.zfill(_PHASH_HEX_LENGTH)
        for band_index in range(_NUM_BANDS):
            band_value = padded[band_index * _BAND_WIDTH : (band_index + 1) * _BAND_WIDTH]
            buckets[(band_index, band_value)].append(pid)

    phash_by_id = {pid: phash for pid, phash in candidates}
    bw_edges: list[tuple[int, int]] = []
    uf = _UnionFind()
    for pid, _phash in candidates:
        uf.find(pid)  # ensure isolated photos still register as their own component

    for bucket_ids in buckets.values():
        if len(bucket_ids) < 2:
            continue
        if len(bucket_ids) > _MAX_BUCKET_FOR_PAIRWISE:
            logger.warning(
                "Duplicate detection: skipping oversized hash bucket (%d photos) to bound runtime",
                len(bucket_ids),
            )
            continue
        unique_ids = list(dict.fromkeys(bucket_ids))
        for i in range(len(unique_ids)):
            for j in range(i + 1, len(unique_ids)):
                a, b = unique_ids[i], unique_ids[j]
                if uf.find(a) == uf.find(b):
                    continue
                sha_a, sha_b = sha_by_id[a], sha_by_id[b]
                if sha_a == sha_b and sha_a in exact_dismissed:
                    continue
                if frozenset((sha_a, sha_b)) in pairs_dismissed:
                    continue
                dist = imagehash.hex_to_hash(phash_by_id[a]) - imagehash.hex_to_hash(phash_by_id[b])
                if dist <= hamming_threshold:
                    if _is_bw_colour_pair(grey_by_id[a], grey_by_id[b]):
                        bw_edges.append((a, b))  # a B&W/colour pair gets its own category
                    else:
                        uf.union(a, b)

    components: dict[int, list[int]] = defaultdict(list)
    for pid, _phash in candidates:
        components[uf.find(pid)].append(pid)

    # True membership size of every group, computed independently of which status
    # ends up "winning" for a given photo -- see the precedence note above. Without
    # this, a photo that's EXACT_DUPLICATE with photo A but also visually similar to
    # photo B would cause B's reported group size to undercount (it would look like
    # B had no visual duplicate at all, since A "lost" its slot in the visual group).
    group_sizes: dict[str, int] = {}
    for sha256, ids in by_sha256.items():
        if len(ids) > 1:
            group_sizes[f"exact:{sha256}"] = len(ids)

    visual_group_count = 0
    visual_groups: dict[int, str] = {}
    for member_ids in components.values():
        if len(member_ids) > 1:
            visual_group_count += 1
            group_id = f"visual:{min(member_ids)}"
            group_sizes[group_id] = len(member_ids)
            for pid in member_ids:
                visual_groups[pid] = group_id
                # EXACT_DUPLICATE always wins for a photo's own displayed status;
                # it does not lose its exact-duplicate group membership just because
                # it's also visually similar to a third, non-identical photo.
                if groups.get(pid, (None, None))[0] == "EXACT_DUPLICATE":
                    continue
                groups[pid] = ("POSSIBLE_VISUAL_DUPLICATE", group_id)

    # --- Black-and-white vs colour versions ---
    bw_edges.extend(_bw_colour_edges(photos, bw_hamming_threshold, sha_by_id, pairs_dismissed))
    bw_uf = _UnionFind()
    for a, b in bw_edges:
        bw_uf.union(a, b)
    bw_components: dict[int, set[int]] = defaultdict(set)
    for a, b in bw_edges:
        bw_components[bw_uf.find(a)].update((a, b))

    bw_group_count = 0
    bw_groups: dict[int, str] = {}
    for member_ids in bw_components.values():
        bw_group_count += 1
        group_id = f"bw:{min(member_ids)}"
        group_sizes[group_id] = len(member_ids)
        for pid in member_ids:
            bw_groups[pid] = group_id
            groups.setdefault(pid, ("BW_COLOUR_DUPLICATE", group_id))  # exact and visual win the badge

    return groups, visual_groups, bw_groups, group_sizes, exact_group_count, visual_group_count, bw_group_count


def _is_bw_colour_pair(grey_a: bool | None, grey_b: bool | None) -> bool:
    return grey_a is not None and grey_b is not None and grey_a != grey_b


def _bw_colour_edges(photos, threshold, sha_by_id, pairs_dismissed) -> list[tuple[int, int]]:
    """(B&W id, colour id) pairs whose colour-independent hashes are within threshold.
    Banded like the visual pass, but only B&W x colour pairs are compared."""
    hashes = {pid: parse_mono_hashes(mono) for pid, _sha, _phash, grey, mono in photos if grey is not None and mono}
    grey_ids = {pid for pid, _sha, _phash, grey, _mono in photos if grey and pid in hashes}
    if not grey_ids or len(grey_ids) == len(hashes):
        return []

    buckets: dict[tuple[int, str], set[int]] = defaultdict(set)
    for pid, pid_hashes in hashes.items():
        for h in pid_hashes:
            padded = str(h).zfill(_PHASH_HEX_LENGTH)
            for band_index in range(_NUM_BANDS):
                buckets[(band_index, padded[band_index * _BAND_WIDTH : (band_index + 1) * _BAND_WIDTH])].add(pid)

    edges: set[tuple[int, int]] = set()
    checked: set[tuple[int, int]] = set()
    for bucket_ids in buckets.values():
        greys = [pid for pid in bucket_ids if pid in grey_ids]
        if not greys or len(greys) == len(bucket_ids):
            continue
        if len(bucket_ids) > _MAX_BUCKET_FOR_PAIRWISE:
            logger.warning(
                "Duplicate detection: skipping oversized B&W hash bucket (%d photos) to bound runtime",
                len(bucket_ids),
            )
            continue
        colours = [pid for pid in bucket_ids if pid not in grey_ids]
        for g in greys:
            for c in colours:
                if (g, c) in checked:
                    continue
                checked.add((g, c))
                if frozenset((sha_by_id[g], sha_by_id[c])) in pairs_dismissed:
                    continue
                if min(int(x - y) for x in hashes[g] for y in hashes[c]) <= threshold:
                    edges.add((g, c))
    return sorted(edges)
