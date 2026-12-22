"""Moving the database folder and mirroring it to a backup location (app/storage.py)."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import storage
from app.config import LOCATION_FILE, AppConfig, read_data_location
from app.db.models import Photo
from app.db.session import init_engine, session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file


@pytest.fixture
def library(tmp_path: Path, monkeypatch, source_dir: Path) -> AppConfig:
    """A data folder with a scanned library in it (database, thumbnails, config)."""
    home = (tmp_path / "app_support").resolve()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(home))
    config = AppConfig(app_support_dir=str(home))
    config.ensure_dirs()
    init_engine(config.db_path)
    for discovered in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, config, discovered)
    config.save()
    return config


def _wait() -> dict:
    deadline = time.time() + 30
    while storage.is_running() and time.time() < deadline:
        time.sleep(0.02)
    return storage.job_status()


def _files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")
            and "keepers.db-" not in p.name and not p.name.endswith(".log")}


def _thumbnail_paths() -> list[str]:
    with session_scope() as session:
        return [p for p in session.execute(select(Photo.thumbnail_path)).scalars() if p]


def test_move_copies_everything_switches_over_and_removes_the_old_copy(library: AppConfig, tmp_path: Path):
    home = library.app_support_path
    before = _files(home)
    photos = len(_thumbnail_paths())
    target = tmp_path / "nas" / "Photo DB"

    storage.start_move(library, target)
    job = _wait()

    assert job["state"] == "done", job
    assert library.app_support_path == target.resolve()
    assert _files(target.resolve()) == before
    assert read_data_location(home) == target.resolve()
    assert [p.name for p in home.iterdir() if p.name != "logs"] == [LOCATION_FILE]  # only the pointer stays
    # The app works on the moved database, and thumbnails are found at their new place.
    paths = _thumbnail_paths()
    assert len(paths) == photos > 0
    assert all(p.startswith(str(target.resolve())) and Path(p).exists() for p in paths)
    # A fresh start finds it through the pointer.
    from app.config import get_config
    assert get_config().app_support_path == target.resolve()


def test_move_into_a_folder_with_files_uses_a_subfolder_and_back_home_drops_the_pointer(library: AppConfig, tmp_path: Path):
    home = library.app_support_path
    shared = tmp_path / "Dropbox"
    shared.mkdir()
    (shared / "holiday.txt").write_text("not ours")

    assert storage.check_move(library, shared)["target"] == str(shared.resolve() / "Keepers")
    storage.start_move(library, shared)
    assert _wait()["state"] == "done"
    assert (shared / "holiday.txt").read_text() == "not ours"
    assert (shared / "Keepers" / "keepers.db").exists()

    storage.start_move(library, home)  # the default folder holds only the pointer: counts as empty
    assert _wait()["state"] == "done"
    assert read_data_location(home) is None
    assert (home / "keepers.db").exists()
    assert not (shared / "Keepers").exists()
    assert (shared / "holiday.txt").exists()


def test_move_is_refused_when_the_target_is_unsuitable(library: AppConfig, tmp_path: Path, source_dir: Path):
    library.source_directories = [str(source_dir)]
    occupied = tmp_path / "Keepers"
    occupied.mkdir()
    (occupied / "something.txt").write_text("x")
    for bad in (library.app_support_path, library.app_support_path / "inside", occupied, source_dir / "db"):
        report = storage.check_move(library, bad)
        assert not report["ok"] and report["problems"], bad
        with pytest.raises(storage.StorageError):
            storage.start_move(library, bad)
    assert (occupied / "something.txt").exists()
    assert library.db_path.exists()


def test_failed_move_leaves_the_database_where_it_was(library: AppConfig, tmp_path: Path, monkeypatch):
    home = library.app_support_path
    before = _files(home)
    target = tmp_path / "flaky"
    real_copy = storage._copy_file
    calls = []

    def failing(source, dest):
        calls.append(source)
        if len(calls) == 3:
            raise OSError("drive unplugged")
        real_copy(source, dest)

    monkeypatch.setattr(storage, "_copy_file", failing)
    storage.start_move(library, target)
    job = _wait()

    assert job["state"] == "failed" and "drive unplugged" in job["error"]
    assert library.app_support_path == home
    assert _files(home) == before
    assert read_data_location(home) is None
    assert not target.exists()  # the partial copy was cleaned up
    assert _thumbnail_paths()  # the database is open again


def test_backup_mirrors_the_data_folder_and_follows_later_changes(library: AppConfig, tmp_path: Path):
    home = library.app_support_path
    drive = tmp_path / "External"
    drive.mkdir()
    storage.set_backup(library, drive)
    backup = Path(library.backup_dir)
    assert backup == drive.resolve()  # empty folder: used as it is

    storage.start_backup(library)
    assert _wait()["state"] == "done"
    assert _files(backup) == _files(home)
    assert library.backup_last_sync
    rows = sqlite3.connect(backup / "keepers.db").execute("SELECT count(*) FROM photos").fetchone()[0]
    assert rows == len(_thumbnail_paths()) + 1  # every photo row, also the corrupt one without thumbnail

    # Lead changes: one cached file goes, one is new, one changes.
    thumbs = sorted(p for p in (home / "thumbnails").rglob("*") if p.is_file())
    gone, changed = thumbs[0], thumbs[1]
    gone.unlink()
    changed.write_bytes(b"new content")
    (home / "models").mkdir(exist_ok=True)
    (home / "models" / "weights.bin").write_bytes(b"\x00" * 100)

    storage.start_backup(library)
    job = _wait()
    assert job["state"] == "done", job
    assert _files(backup) == _files(home)
    assert not (backup / gone.relative_to(home)).exists()
    assert (backup / changed.relative_to(home)).read_bytes() == b"new content"
    assert _files(home)  # the lead is never touched


def test_backup_never_writes_into_a_folder_with_other_files(library: AppConfig, tmp_path: Path):
    drive = tmp_path / "External"
    drive.mkdir()
    (drive / "tax-2024.pdf").write_text("important")
    storage.set_backup(library, drive)
    assert Path(library.backup_dir) == drive.resolve() / "Keepers Backup"  # its own subfolder

    # Someone fills the folder before the first sync: nothing is written or removed.
    Path(library.backup_dir).mkdir()
    (Path(library.backup_dir) / "other.txt").write_text("keep me")
    storage.start_backup(library)
    job = _wait()
    assert job["state"] == "failed"
    assert (Path(library.backup_dir) / "other.txt").read_text() == "keep me"
    assert (drive / "tax-2024.pdf").read_text() == "important"
    assert not (Path(library.backup_dir) / "keepers.db").exists()


def test_removing_the_backup_location_keeps_its_files(library: AppConfig, tmp_path: Path):
    storage.set_backup(library, tmp_path / "External")
    storage.start_backup(library)
    assert _wait()["state"] == "done"
    backup = Path(library.backup_dir)
    storage.set_backup(library, None)
    assert library.backup_dir == "" and (backup / "keepers.db").exists()
    # Choosing it again recognises the existing backup.
    report = storage.check_backup(library, backup)
    assert report["ok"] and report["notes"]


def test_auto_backup_is_due_once_a_day_and_only_when_connected(library: AppConfig, tmp_path: Path):
    import datetime
    assert not storage.auto_backup_due(library)  # no backup location
    storage.set_backup(library, tmp_path / "External", auto=True)
    assert storage.auto_backup_due(library)
    storage.start_backup(library)
    assert _wait()["state"] == "done"
    assert not storage.auto_backup_due(library)
    assert storage.auto_backup_due(library, datetime.datetime.now() + datetime.timedelta(hours=25))
    library.backup_dir = "/Volumes/NotConnectedDrive/Keepers Backup"
    assert not storage.auto_backup_due(library, datetime.datetime.now() + datetime.timedelta(hours=25))


def test_app_shows_a_notice_instead_of_an_empty_library_when_the_moved_database_is_away(tmp_path: Path, monkeypatch):
    home = tmp_path / "app_support"
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(home))
    from app.config import write_data_location
    from app.main import app

    away = tmp_path / "unplugged" / "Keepers"
    write_data_location(home, away)
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 503 and "isn't connected" in page.text
        assert client.get("/api/photos").status_code == 503
        status = client.get("/api/storage").json()
        assert status["available"] is False and status["missing_dir"] == str(away)
        assert not (home / "keepers.db").exists()  # no empty database was started in its place

        # The drive comes back: the next request just works.
        config = AppConfig(app_support_dir=str(away))
        config.ensure_dirs()
        init_engine(config.db_path)
        config.save()
        assert client.get("/").status_code == 200
        assert client.get("/api/storage").json()["data_dir"] == str(away)


def test_storage_api_moves_and_reports(tmp_path: Path, monkeypatch):
    home = (tmp_path / "app_support").resolve()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(home))
    from app.main import app

    with TestClient(app) as client:
        status = client.get("/api/storage", params={"size": True}).json()
        assert status["is_default"] and status["data_dir"] == str(home) and status["size_bytes"] > 0
        target = tmp_path / "elsewhere"
        check = client.post("/api/storage/move/check", json={"folder": str(target)}).json()
        assert check["ok"] and check["target"] == str(target.resolve())
        assert client.post("/api/storage/move/start", json={"folder": str(target)}).status_code == 200
        assert _wait()["state"] == "done"
        status = client.get("/api/storage").json()
        assert status["data_dir"] == str(target.resolve()) and not status["is_default"]
        assert client.get("/").status_code == 200
        assert client.post("/api/storage/move/start", json={"folder": str(target)}).status_code == 409


def test_old_preview_cache_is_reported_deleted_and_left_out_of_move_and_backup(library: AppConfig, tmp_path: Path):
    previews = library.app_support_path / "previews"
    previews.mkdir()
    for name in ("a.jpg", "b.jpg"):
        (previews / name).write_bytes(b"x" * 1000)
    assert storage.legacy_previews(library) == {"files": 2, "bytes": 2000}
    assert "previews/a.jpg" not in {r.replace("\\", "/") for r in storage._list_files(library.app_support_path)}

    storage.set_backup(library, tmp_path / "External")
    storage.start_backup(library)
    assert _wait()["state"] == "done"
    assert not (Path(library.backup_dir) / "previews").exists()

    assert storage.clear_legacy_previews(library) == {"files": 2, "bytes": 2000}
    assert storage.legacy_previews(library) is None and not previews.exists()


# --- Faster backup sync (several files at once, caches written straight to their name) --

def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    """Every file below root (database files and the marker left out): content and modified time."""
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*")
            if p.is_file() and "keepers.db" not in p.name and p.name != storage.BACKUP_MARKER}


def _add_cache_files(home: Path, count: int = 60) -> None:
    for i in range(count):
        folder = home / ("face_crops", "content_embeddings", "blur_crop_features", "rotation_features")[i % 4]
        folder.mkdir(exist_ok=True)
        (folder / f"f{i:04d}.bin").write_bytes(os.urandom(500 + i * 37))
        hour_ago = time.time() - 3600  # as caches are: written well before a sync
        os.utime(folder / f"f{i:04d}.bin", (hour_ago, hour_ago))
    (home / "models").mkdir(exist_ok=True)
    (home / "models" / "head.npz").write_bytes(os.urandom(300_000))


def _same_mirror(home: Path, backup: Path) -> None:
    lead, mirror = _snapshot(home), _snapshot(backup)
    for rel in ("logs/app.log", "config.json"):  # the app keeps logging, and notes the sync in its config
        lead.pop(rel, None), mirror.pop(rel, None)
    assert mirror.keys() == lead.keys()
    for rel, (content, mtime) in lead.items():
        assert mirror[rel][0] == content, rel
        assert abs(mirror[rel][1] - mtime) < 1_000_000, rel  # modified time kept


def test_parallel_backup_yields_an_identical_mirror_and_counts_files(library: AppConfig, tmp_path: Path):
    home = library.app_support_path
    _add_cache_files(home, 200)
    storage.set_backup(library, tmp_path / "External")
    lead_before = _snapshot(home)
    storage.start_backup(library)
    job = _wait()
    assert job["state"] == "done", job
    backup = Path(library.backup_dir)
    _same_mirror(home, backup)
    assert job["done_files"] == job["total_files"] > 200 and job["done_bytes"] == job["total_bytes"]
    assert not list(backup.rglob("*.part"))
    # The database and config.json are copied as before.
    assert sqlite3.connect(backup / "keepers.db").execute("PRAGMA quick_check").fetchone() == ("ok",)
    assert (backup / "config.json").read_bytes() == lead_before["config.json"][0]
    # The lead is never written (only the app itself notes the time of the sync in its config).
    lead_after = _snapshot(home)
    for rel in ("logs/app.log", "config.json"):
        lead_before.pop(rel, None), lead_after.pop(rel, None)
    assert lead_after == lead_before


def test_an_interrupted_backup_is_repaired_by_the_next_sync(library: AppConfig, tmp_path: Path, monkeypatch):
    home = library.app_support_path
    _add_cache_files(home)
    storage.set_backup(library, tmp_path / "External")
    backup = Path(library.backup_dir)

    # The drive goes away in the middle of the copies: a cache file and the model are cut short.
    real_copyobj, real_copyfile = storage.shutil.copyfileobj, storage.shutil.copyfile
    def cut_short(src, out, length=0):
        out.write(src.read(100))
        raise OSError("drive unplugged")
    def cut_short_file(src, dst, **kw):
        Path(dst).write_bytes(Path(src).read_bytes()[:100])
        raise OSError("drive unplugged")
    monkeypatch.setattr(storage.shutil, "copyfileobj", cut_short)
    monkeypatch.setattr(storage.shutil, "copyfile", cut_short_file)
    storage.start_backup(library)
    job = _wait()
    assert job["state"] == "failed" and "unplugged" in job["error"]
    assert not (backup / "models" / "head.npz").exists()  # never half-written under its real name
    monkeypatch.setattr(storage.shutil, "copyfileobj", real_copyobj)
    monkeypatch.setattr(storage.shutil, "copyfile", real_copyfile)

    # The app was closed while writing: half files under their real name (newer time, as a
    # copy cut short leaves them), and one that kept even its full size, plus a leftover .part.
    crops = sorted((home / "face_crops").iterdir())
    for crop in crops[:3]:
        (backup / "face_crops").mkdir(parents=True, exist_ok=True)
        (backup / crop.relative_to(home)).write_bytes(crop.read_bytes()[:50])
    same_size = backup / crops[3].relative_to(home)
    same_size.write_bytes(b"\0" * crops[3].stat().st_size)
    (backup / "models").mkdir(exist_ok=True)
    (backup / "models" / ".head.npz.part").write_bytes(b"half")

    storage.start_backup(library)
    job = _wait()
    assert job["state"] == "done", job
    _same_mirror(home, backup)  # every damaged file copied again
    assert library.backup_last_sync


def test_cancelling_a_parallel_backup_stops_quickly_and_the_next_sync_finishes(library: AppConfig, tmp_path: Path, monkeypatch):
    home = library.app_support_path
    _add_cache_files(home, 800)
    storage.set_backup(library, tmp_path / "External")
    backup = Path(library.backup_dir)
    real = storage._copy_cache_file
    def slow(source, dest):
        time.sleep(0.05)
        real(source, dest)
    monkeypatch.setattr(storage, "_copy_cache_file", slow)

    storage.start_backup(library)
    deadline = time.time() + 10
    while not storage.job_status()["files_per_s"] and time.time() < deadline:
        time.sleep(0.01)
    running = storage.job_status()
    assert running["state"] == "running" and running["files_per_s"] and running["eta_s"] is not None
    started = time.time()
    storage.cancel()
    job = _wait()
    assert job["state"] == "cancelled" and time.time() - started < 1.0
    assert job["done_files"] < job["total_files"]
    assert not (backup / "keepers.db").exists()  # stopped before the database

    monkeypatch.setattr(storage, "_copy_cache_file", real)
    storage.start_backup(library)
    job = _wait()
    assert job["state"] == "done", job
    assert job["total_files"] < 800  # resumed: what was already there is not copied again
    _same_mirror(home, backup)


def test_backup_never_writes_through_a_link_outside_the_backup_folder(library: AppConfig, tmp_path: Path):
    home = library.app_support_path
    _add_cache_files(home, 8)
    storage.set_backup(library, tmp_path / "External")
    backup = Path(library.backup_dir)
    storage.start_backup(library)
    assert _wait()["state"] == "done"

    outside = tmp_path / "someone-elses.txt"
    outside.write_text("keep me")
    crop = sorted((home / "face_crops").iterdir())[0]
    in_backup = backup / crop.relative_to(home)
    in_backup.unlink()
    in_backup.symlink_to(outside)
    # And a hard link to another file outside, where an older copy of a crop sits.
    other_crop = sorted((home / "face_crops").iterdir())[1]
    outside_hard = tmp_path / "hard-linked.bin"
    outside_hard.write_bytes(b"also keep me")
    hard_in_backup = backup / other_crop.relative_to(home)
    hard_in_backup.unlink()
    os.link(outside_hard, hard_in_backup)

    storage.start_backup(library)
    assert _wait()["state"] == "done"
    assert outside.read_text() == "keep me" and outside_hard.read_bytes() == b"also keep me"
    assert not in_backup.is_symlink() and in_backup.read_bytes() == crop.read_bytes()
    assert hard_in_backup.read_bytes() == other_crop.read_bytes()
