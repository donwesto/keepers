"""The one-time move from the app's earlier name, Photo Quality, to Keepers.

Earlier versions kept their data in ~/Library/Application Support/PhotoQuality, in a
database called photoquality.db, and marked their backups with .photoquality-backup.json.
On the first start under the new name that folder becomes the Keepers folder and the
database gets its new name. Nothing else in the folder changes. It runs before the
database is opened. Every step can run again, so a start that is cut short (power gone,
app killed) is finished by the next one.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from app.config import DB_FILENAME, read_data_location
from app.safe_file_operations import rename_app_data_folder

OLD_HOME = Path.home() / "Library" / "Application Support" / "PhotoQuality"
OLD_DB_FILENAME = "photoquality.db"
OLD_DATA_FOLDER_NAME = "PhotoQuality"
OLD_BACKUP_FOLDER_NAME = "PhotoQuality Backup"
OLD_BACKUP_MARKER = ".photoquality-backup.json"

_DB_SUFFIXES = ("", "-wal", "-shm", "-journal")

logger = logging.getLogger("keepers.app")


class MigrationError(RuntimeError):
    """The old data couldn't be taken over; the app must not start with an empty library."""


def _rename_database(folder: Path) -> bool:
    """photoquality.db (and its side files) in `folder` becomes keepers.db. False when
    there was nothing to rename."""
    old, new = folder / OLD_DB_FILENAME, folder / DB_FILENAME
    if not old.exists() or new.exists():
        return False
    in_use = (f"Couldn't take over {old}: another program has it open. Is an older copy of "
              "the app still running? Quit it and start again.")
    try:
        # Fold the write-ahead log into the database first, so the file renamed below is
        # complete on its own.
        conn = sqlite3.connect(old, timeout=2)
        try:
            busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise MigrationError(f"{in_use} ({exc})") from exc
    # SQLite removes the log when the last connection closes; if it is still there,
    # another process (an older copy of the app) has the database open: nothing is renamed.
    if busy or (folder / f"{OLD_DB_FILENAME}-wal").exists():
        raise MigrationError(in_use)
    # The side files go first and the database last: once keepers.db exists, this step
    # counts as done.
    for suffix in reversed(_DB_SUFFIXES):
        source = folder / f"{OLD_DB_FILENAME}{suffix}"
        if source.exists():
            os.replace(source, folder / f"{DB_FILENAME}{suffix}")
    logger.info("Renamed the database in %s from %s to %s", folder, OLD_DB_FILENAME, DB_FILENAME)
    return True


def _repoint_thumbnails(db_path: Path, old_dir: Path, new_dir: Path) -> int:
    """Photo rows remember their thumbnail by its full path; after the folder's rename
    that path starts with the new folder."""
    if not db_path.exists():
        return 0
    old, new = str(old_dir).rstrip("/") + "/", str(new_dir).rstrip("/") + "/"
    conn = sqlite3.connect(db_path)
    try:
        changed = conn.execute(
            "UPDATE photos SET thumbnail_path = ? || substr(thumbnail_path, ?) WHERE substr(thumbnail_path, 1, ?) = ?",
            (new, len(old) + 1, len(old), old),
        ).rowcount
        conn.commit()
    except sqlite3.OperationalError:  # no photos table yet
        changed = 0
    finally:
        conn.close()
    return changed


def migrate(home: Path, old_home: Path | None) -> None:
    """Take over the data of the earlier name. `home` is the Keepers data folder;
    `old_home` the PhotoQuality one, or None when the old folder isn't to be looked at
    (a data folder chosen with KEEPERS_APP_SUPPORT_DIR, like the demo library)."""
    if old_home is not None and old_home.is_dir() and not home.exists():
        # The database is renamed and its rows repointed while it is still in the old
        # folder, and the folder is renamed last: until then, the next start does it all again.
        _rename_database(old_home)
        changed = _repoint_thumbnails(old_home / DB_FILENAME, old_home, home)
        rename_app_data_folder(old_home, home)
        logger.info("Moved the app's data from %s to %s (%s thumbnail paths updated)", old_home, home, changed)
    elif old_home is not None and old_home.is_dir():
        logger.warning("Both %s and %s exist; the old folder is left as it is.", old_home, home)

    # A database that was moved elsewhere (location.json) keeps its folder, but gets the new file name.
    data = read_data_location(home) or home
    if data.is_dir():
        _rename_database(data)
