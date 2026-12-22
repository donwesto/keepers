"""Taking over the data of the app's earlier name (Photo Quality) on the first start as Keepers."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app import storage
from app.config import AppConfig, LOCATION_FILE
from app.legacy_name import MigrationError, migrate


def _old_library(folder: Path, photos: int = 3) -> None:
    """A data folder as the earlier version left it: photoquality.db in WAL mode with rows
    still in the log, thumbnails remembered by their full path."""
    (folder / "thumbnails").mkdir(parents=True)
    (folder / "config.json").write_text("{}")
    conn = sqlite3.connect(folder / "photoquality.db")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")  # keep the rows in the -wal file
    conn.execute("CREATE TABLE photos (id INTEGER PRIMARY KEY, thumbnail_path TEXT)")
    for i in range(photos):
        (folder / "thumbnails" / f"{i}.jpg").write_bytes(b"jpg")
        conn.execute("INSERT INTO photos (thumbnail_path) VALUES (?)", (str(folder / "thumbnails" / f"{i}.jpg"),))
    conn.execute("INSERT INTO photos (thumbnail_path) VALUES (NULL)")
    conn.commit()
    conn.close()


def _thumbnails(db: Path) -> list[str | None]:
    conn = sqlite3.connect(db)
    try:
        return [r[0] for r in conn.execute("SELECT thumbnail_path FROM photos ORDER BY id")]
    finally:
        conn.close()


def test_old_folder_becomes_the_keepers_folder(tmp_path: Path):
    old, home = tmp_path / "PhotoQuality", tmp_path / "Keepers"
    _old_library(old)

    migrate(home, old)

    assert not old.exists()
    assert (home / "keepers.db").exists() and (home / "config.json").exists()
    assert not list(home.glob("photoquality.db*"))
    paths = _thumbnails(home / "keepers.db")
    assert len(paths) == 4 and paths[-1] is None  # every row, also the ones only in the log
    assert all(Path(p).parent == home / "thumbnails" and Path(p).exists() for p in paths[:-1])

    migrate(home, old)  # the next start: nothing left to do
    assert _thumbnails(home / "keepers.db") == paths


def test_a_start_cut_short_is_finished_by_the_next(tmp_path: Path):
    old, home = tmp_path / "PhotoQuality", tmp_path / "Keepers"
    _old_library(old)
    (old / "photoquality.db").rename(old / "keepers.db")  # stopped after renaming the database

    migrate(home, old)

    assert not old.exists()
    assert all(p is None or p.startswith(f"{home}/thumbnails/") for p in _thumbnails(home / "keepers.db"))


def test_nothing_is_touched_when_both_folders_exist(tmp_path: Path):
    old, home = tmp_path / "PhotoQuality", tmp_path / "Keepers"
    _old_library(old)
    home.mkdir()

    migrate(home, old)

    assert (old / "photoquality.db").exists() and not (home / "keepers.db").exists()


def test_a_chosen_data_folder_never_takes_over_the_old_one(tmp_path: Path):
    old, demo = tmp_path / "PhotoQuality", tmp_path / "Demo"
    _old_library(old)

    migrate(demo, None)

    assert (old / "photoquality.db").exists() and not demo.exists()


def test_a_database_moved_elsewhere_is_renamed_where_it_is(tmp_path: Path):
    old, home, drive = tmp_path / "PhotoQuality", tmp_path / "Keepers", tmp_path / "Drive" / "PhotoQuality"
    _old_library(drive)
    old.mkdir()
    (old / LOCATION_FILE).write_text(json.dumps({"data_dir": str(drive)}))

    migrate(home, old)

    assert (home / LOCATION_FILE).exists() and not old.exists()
    assert (drive / "keepers.db").exists() and not (drive / "photoquality.db").exists()
    assert len(_thumbnails(drive / "keepers.db")) == 4


@pytest.mark.parametrize("writing", [True, False])
def test_a_database_still_in_use_is_not_renamed(tmp_path: Path, writing: bool):
    old, home = tmp_path / "PhotoQuality", tmp_path / "Keepers"
    _old_library(old)
    holder = sqlite3.connect(old / "photoquality.db")  # an older copy of the app, still running
    if writing:
        holder.execute("BEGIN EXCLUSIVE")
    else:
        holder.execute("SELECT count(*) FROM photos").fetchone()  # open, but idle
    try:
        with pytest.raises(MigrationError):
            migrate(home, old)
    finally:
        holder.rollback()
        holder.close()
    assert (old / "photoquality.db").exists() and not home.exists()


def test_a_backup_from_the_earlier_name_is_kept_up_to_date(tmp_path: Path, monkeypatch):
    home = (tmp_path / "Keepers").resolve()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(home))
    config = AppConfig(app_support_dir=str(home))
    config.ensure_dirs()
    conn = sqlite3.connect(config.db_path)
    conn.execute("CREATE TABLE photos (id INTEGER PRIMARY KEY, thumbnail_path TEXT)")
    conn.commit()
    conn.close()
    (home / "thumbnails" / "1.jpg").write_bytes(b"jpg")
    config.save()

    backup = (tmp_path / "Drive" / "photool_backup").resolve()
    (backup / "thumbnails").mkdir(parents=True)
    (backup / "thumbnails" / "1.jpg").write_bytes(b"jpg")
    (backup / "photoquality.db").write_bytes(b"old database")
    (backup / ".photoquality-backup.json").write_text(json.dumps({"source": "x", "last_sync": "2026-12-01T10:00:00"}))

    assert storage.check_backup(config, backup)["ok"]
    storage.set_backup(config, backup)
    assert Path(config.backup_dir) == backup  # recognised as a backup, not given a subfolder
    assert config.backup_last_sync == "2026-12-01T10:00:00"

    storage.start_backup(config)
    import time
    deadline = time.time() + 30
    while storage.is_running() and time.time() < deadline:
        time.sleep(0.02)
    assert storage.job_status()["state"] == "done", storage.job_status()
    assert (backup / ".keepers-backup.json").exists() and not (backup / ".photoquality-backup.json").exists()
    assert (backup / "keepers.db").exists() and not (backup / "photoquality.db").exists()
