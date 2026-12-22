"""One-time repair: fill in capture dates the scanner used to miss.

Until the fix in app/scanner/metadata.py, DateTimeOriginal was looked up in the wrong
EXIF block, so no photo got a capture date and "year" / date sorting fell back to the
file's modified time. A rescan doesn't help, because it skips unchanged files. This
reads only each file's EXIF header (no pixel decoding) and writes nothing but the
capture_date column. Photos on an unplugged drive are skipped.

repair_video_dates() does the same for videos that were filed under the date they were
last saved instead of the date they were recorded (see app/video.py).
"""

from __future__ import annotations

import os

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import VIDEO_EXTENSIONS
from app.db.crud import photo_is_present
from app.db.models import Photo
from app.volumes import volume_connected
from app.scanner.metadata import extract_metadata
from app.video import apple_creation_date


def backfill_capture_dates(session: Session, dry_run: bool = False, batch_size: int = 500) -> dict:
    rows = session.execute(
        select(Photo.id, Photo.path).where(photo_is_present(), Photo.capture_date.is_(None))
    ).all()
    counts = {"checked": 0, "filled": 0, "no_date_in_file": 0, "unreadable": 0, "drive_not_connected": 0}
    pending = 0
    for photo_id, path in rows:
        counts["checked"] += 1
        if not volume_connected(path):
            counts["drive_not_connected"] += 1
            continue
        try:
            with Image.open(path) as image:  # header only; pixels are never decoded
                capture_date = extract_metadata(image).capture_date
        except Exception:  # noqa: BLE001 - missing/unreadable file: count it, keep going
            counts["unreadable"] += 1
            continue
        if capture_date is None:
            counts["no_date_in_file"] += 1
            continue
        counts["filled"] += 1
        if not dry_run:
            session.get(Photo, photo_id).capture_date = capture_date
            pending += 1
            if pending >= batch_size:
                session.commit()
                pending = 0
    if not dry_run:
        session.commit()
    return counts


def repair_video_dates(session: Session, dry_run: bool = True) -> dict:
    """Sets capture_date to the Apple recording date, for the videos that have one and
    are filed under something else. Reads the video files, never writes to them."""
    rows = session.execute(
        select(Photo.id, Photo.path, Photo.capture_date).where(
            photo_is_present(), Photo.extension.in_(sorted(VIDEO_EXTENSIONS)))
    ).all()
    counts = {
        "checked": 0, "changed": 0, "other_year": 0, "other_day": 0, "other_time": 0, "had_no_date": 0,
        "already_right": 0, "no_apple_date": 0, "unreadable": 0, "drive_not_connected": 0,
    }
    for video_id, path, current in rows:
        counts["checked"] += 1
        if not volume_connected(path):
            counts["drive_not_connected"] += 1
            continue
        if not os.path.isfile(path) or not os.access(path, os.R_OK):
            counts["unreadable"] += 1
            continue
        recorded = apple_creation_date(path)
        if recorded is None:
            counts["no_apple_date"] += 1
            continue
        if recorded == current:
            counts["already_right"] += 1
            continue
        counts["changed"] += 1
        if current is None:
            counts["had_no_date"] += 1
        elif current.year != recorded.year:
            counts["other_year"] += 1
        elif current.date() != recorded.date():
            counts["other_day"] += 1
        else:
            counts["other_time"] += 1
        if not dry_run:
            session.get(Photo, video_id).capture_date = recorded
    if not dry_run:
        session.commit()
    return counts
