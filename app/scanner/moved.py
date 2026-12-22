"""Recognising a photo that was moved or renamed outside the app (Finder, say).

A moved file looks like two things at once: a known photo whose file is gone, and a new
file nobody knows. Everything about a photo -- marks, ratings, labels, verdicts, its
analysis -- hangs on its row, so the row follows the file instead of being removed and
started afresh. Only database fields change; no file is touched.

A file counts as the same photo when its size and modification time match (moving a
file keeps both) and its name does too, or else its content hash does. A known photo
only counts as gone when its disk is connected: on an unplugged drive every photo looks
gone, and a copy on another disk mustn't take its place.
"""

from __future__ import annotations

import datetime
import os
from collections import defaultdict
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Photo
from app.scanner.discovery import DiscoveredFile
from app.scanner.hashing import sha256_of_file
from app.volumes import volume_connected

_SAME_TIME_SECONDS = 1  # as when a scan decides a file is unchanged


def is_gone(path: str) -> bool:
    return volume_connected(path) and not os.path.exists(path)


def relink(photo: Photo, new_path: str) -> None:
    """The photo's file is now at new_path; everything else about it stays."""
    path = Path(new_path)
    photo.path = str(path)
    photo.filename = path.name
    photo.directory = str(path.parent)
    photo.extension = path.suffix.lower()
    photo.is_missing = False
    photo.missing_since = None


def _mtime(seconds: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(seconds, tz=datetime.timezone.utc).replace(tzinfo=None)


class MovedPhotos:
    """Finds the known photo a new file used to be. Loads its index on the first new
    file, so a scan of unchanged files pays nothing."""

    def __init__(self) -> None:
        self._by_size: dict[int, list[tuple]] | None = None

    def _load(self, session: Session) -> dict[int, list[tuple]]:
        if self._by_size is None:
            self._by_size = defaultdict(list)
            for row in session.execute(
                select(Photo.id, Photo.path, Photo.filename, Photo.file_size, Photo.filesystem_modified_date, Photo.sha256)
                .where(Photo.is_deleted.is_(False), Photo.scan_status == "ANALYZED")
            ):
                self._by_size[row.file_size].append(row)
        return self._by_size

    def find(self, session: Session, new_path: str, size: int, mtime: float) -> int | None:
        """The id of the photo whose file is gone and is this one, if any; each photo
        is found once."""
        rows = self._load(session).get(size, [])
        when = _mtime(mtime)
        same_time = [r for r in rows if r.filesystem_modified_date is not None and r.path != new_path
                     and abs((r.filesystem_modified_date - when).total_seconds()) <= _SAME_TIME_SECONDS]
        gone = [r for r in same_time if is_gone(r.path)]
        if not gone:
            return None
        name = os.path.basename(new_path)
        match = next((r for r in gone if r.filename == name), None)
        if match is None:  # renamed as well: only the content can tell
            try:
                digest = sha256_of_file(new_path)
            except OSError:
                return None
            match = next((r for r in gone if r.sha256 == digest), None)
        if match is not None:
            self._by_size[size] = [r for r in rows if r is not match]
            return match.id
        return None

    def take(self, session: Session, discovered: DiscoveredFile) -> Photo | None:
        found = self.find(session, discovered.path, discovered.file_size, discovered.filesystem_modified_time)
        if found is None:
            return None
        photo = session.get(Photo, found)
        relink(photo, discovered.path)
        return photo


def moved_by_content(session: Session, sha256: str, new_path: str) -> Photo | None:
    """A photo with this content whose file is gone: the file was moved and touched."""
    for photo in session.execute(select(Photo).where(Photo.sha256 == sha256, Photo.is_deleted.is_(False))).scalars():
        if photo.path != new_path and is_gone(photo.path):
            return photo
    return None
