"""Sync library": bring the database in line with the disk. A photo whose file was moved
or renamed within the library keeps its row at the new place (see scanner/moved.py); the
rows of photos whose file is really gone are removed.

Two steps, like deletion: check() reports what it would do, purge() does exactly that
after re-verifying each one. Only database rows and this app's
own cached thumbnails/previews are removed -- never a source file. Audit records
(deletion/rotation history) are kept; their photo_id simply becomes NULL.

A file only counts as gone when the disk it lives on is connected: an unplugged
USB drive must never look like "all of those photos were deleted".
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Photo
from app.safe_file_operations import remove_cached_image
from app.scanner.discovery import discover_images
from app.scanner.moved import MovedPhotos, is_gone, relink
from app.scanner.duplicate_detection import refresh_group_after_removal
from app.scanner.thumbnails import preview_path_for, thumbnail_path_for
from app.volumes import volume_connected, volume_root

# Why a row is a removal candidate (its file is gone in every case).
DELETED_IN_APP = "deleted_in_app"  # trashed through this app
MISSING = "missing"  # a rescan already noticed it was gone
GONE = "gone"  # deleted outside the app (e.g. Finder) since the last scan


@dataclass
class SyncReport:
    checked: int = 0
    candidates: dict[int, str] = field(default_factory=dict)  # photo id -> reason
    by_reason: Counter = field(default_factory=Counter)
    by_folder: Counter = field(default_factory=Counter)  # top folders of the candidates
    unavailable_volumes: Counter = field(default_factory=Counter)  # volume -> rows skipped
    restored: int = 0  # deleted through the app, but the file is back (e.g. put back from Trash)
    moved: dict[int, str] = field(default_factory=dict)  # photo id -> where its file is now
    moved_folders: Counter = field(default_factory=Counter)  # the new folders


def _find_moved(session: Session, report: SyncReport, roots: list[str], known_paths: set[str]) -> None:
    """Looks through the library's folders for the files of photos that seem gone.
    Photos deleted through the app aren't looked for: those were meant to go."""
    finder = MovedPhotos()
    for root in roots:
        for found in discover_images(root):
            if found.path in known_paths:
                continue
            photo_id = finder.find(session, found.path, found.file_size, found.filesystem_modified_time)
            if photo_id in report.candidates:
                reason = report.candidates.pop(photo_id)
                folder = session.get(Photo, photo_id).directory
                report.by_reason[reason] -= 1
                report.by_folder[folder] -= 1
                report.by_folder += Counter()  # drops the folders at zero
                report.moved[photo_id] = found.path
                report.moved_folders[found.directory] += 1


def check(session: Session, roots: list[str] = ()) -> SyncReport:
    """What a sync would do. roots: the connected library folders, searched for files
    that were moved (a walk through them, only if some photo seems gone)."""
    report = SyncReport()
    rows = session.execute(
        select(Photo.id, Photo.path, Photo.directory, Photo.is_deleted, Photo.is_missing)
    ).all()
    mounted: dict[str | None, bool] = {}
    for photo_id, path, directory, is_deleted, is_missing in rows:
        report.checked += 1
        volume = volume_root(path)
        if volume not in mounted:
            mounted[volume] = volume is None or os.path.ismount(volume)
        if not mounted[volume]:
            report.unavailable_volumes[volume] += 1
            continue
        if os.path.exists(path):
            if is_deleted:
                report.restored += 1  # left alone: rescanning its folder brings it back
            continue
        reason = DELETED_IN_APP if is_deleted else MISSING if is_missing else GONE
        report.candidates[photo_id] = reason
        report.by_reason[reason] += 1
        report.by_folder[directory] += 1
    if roots and any(reason != DELETED_IN_APP for reason in report.candidates.values()):
        _find_moved(session, report, list(roots), {path for _i, path, _d, _del, _m in rows})
    return report


def apply_moves(session: Session, moved: dict[int, str]) -> int:
    """The rows of moved photos follow their files, re-checked right before each one."""
    done = 0
    for photo_id, new_path in moved.items():
        photo = session.get(Photo, photo_id)
        if photo is None or not is_gone(photo.path) or not os.path.exists(new_path):
            continue
        if session.execute(select(Photo.id).where(Photo.path == new_path)).first():
            continue
        relink(photo, new_path)
        done += 1
    session.flush()
    return done


def purge(session: Session, photo_ids: list[int]) -> dict:
    """Remove the rows of these photos, re-checking right before each one that its
    file is still gone and its disk still connected (anything else is skipped).

    Returns the content hashes whose cached images no remaining row uses; delete
    those with remove_cached_images() only AFTER the session has committed."""
    removed, skipped = 0, 0
    groups: set[str] = set()
    hashes: set[str] = set()
    for photo_id in photo_ids:
        photo = session.get(Photo, photo_id)
        if photo is None:
            continue
        if not volume_connected(photo.path) or os.path.exists(photo.path):
            skipped += 1
            continue
        if photo.duplicate_group_id:
            groups.add(photo.duplicate_group_id)
        if photo.sha256:
            hashes.add(photo.sha256)
        session.delete(photo)  # analysis/labels/reasons cascade; audit rows get photo_id NULL
        removed += 1
    session.flush()

    for group_id in groups:
        refresh_group_after_removal(session, group_id)

    # Cached images are shared by identical files, so keep any still used by a remaining row.
    still_used = set(session.execute(select(Photo.sha256).where(Photo.sha256.in_(hashes))).scalars()) if hashes else set()
    return {"removed": removed, "skipped": skipped, "unused_hashes": sorted(hashes - still_used)}


def remove_cached_images(hashes: list[str], thumbnails_dir: Path, previews_dir: Path) -> int:
    """Delete this app's cached thumbnail/preview for each hash; returns bytes freed."""
    freed = 0
    cache_dirs = (thumbnails_dir, previews_dir)
    for sha in hashes:
        for cached in (thumbnail_path_for(thumbnails_dir, sha), preview_path_for(previews_dir, sha)):
            freed += remove_cached_image(cached, cache_dirs)
    return freed
