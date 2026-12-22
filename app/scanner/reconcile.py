"""Reconciles the database with what a completed scan actually found on disk.

A scan only ever adds or updates rows for files it discovers. Without this step,
a photo removed or moved outside the app (Finder, another tool) would keep its
row, thumbnail and duplicate-group membership forever.

This only flips a DB flag (Photo.is_missing). It never touches a source file,
never deletes a row, and is fully reversible: process_file() clears the flag
as soon as the file is discovered again.
"""

from __future__ import annotations

import datetime
import logging
import os
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Photo
from app.scanner.duplicate_detection import refresh_group_after_removal

logger = logging.getLogger("keepers.app")


def mark_missing_photos(session: Session, root_path: str, seen_paths: set[str]) -> int:
    """Flags every present photo under `root_path` that the scan did not see and
    that really isn't on disk anymore. Returns how many photos were newly flagged.

    Must only be called after a scan of `root_path` ran to completion -- a
    cancelled scan hasn't seen everything, and would flag files it never reached.
    """
    root = Path(root_path)
    if not root.is_dir():
        # Unmounted volume / unplugged drive: every file would look "missing".
        logger.warning("Skipping missing-file check: %s is not accessible", root_path)
        return 0

    prefix = str(root).rstrip(os.sep) + os.sep
    candidates = session.execute(
        select(Photo).where(
            Photo.path.startswith(prefix, autoescape=True),
            Photo.is_deleted.is_(False),
            Photo.is_missing.is_not(True),
        )
    ).scalars().all()

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    flagged = 0
    for photo in candidates:
        if photo.path in seen_paths:
            continue
        # Discovery skips unreadable directories silently; double-check before flagging.
        if os.path.exists(photo.path):
            continue
        old_group = photo.duplicate_group_id
        photo.is_missing = True
        photo.missing_since = now
        photo.duplicate_status = "UNIQUE"
        photo.duplicate_group_id = None
        photo.duplicate_group_size = 1
        session.flush()
        refresh_group_after_removal(session, old_group)
        flagged += 1

    if flagged:
        logger.info("Marked %d photo(s) under %s as missing from disk", flagged, root_path)
    return flagged
