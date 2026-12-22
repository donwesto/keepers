"""'Sync library' removes database rows of photos whose file is gone -- and only those.

It must never touch a source file, never treat an unplugged drive as "everything was
deleted", keep the deletion audit trail, and remove exactly what the check reported."""

from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import DeletionAudit, Photo
from app.db.session import init_engine, session_scope
from app import library_sync, tag_decisions
from app.scanner import moved as moved_module
from app.scanner import pipeline
from app.scanner.discovery import discover_images
from app.scanner.moved import MovedPhotos
from app.scanner.pipeline import process_file


@pytest.fixture
def client(tmp_path: Path, monkeypatch, source_dir: Path):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as c:
        config = c.app.state.config
        config.source_directories = [str(source_dir)]
        for discovered in discover_images(str(source_dir)):
            with session_scope() as session:
                process_file(session, config, discovered)
        yield c


def _photo(name: str) -> Photo:
    with session_scope() as session:
        return session.execute(select(Photo).where(Photo.filename == name)).scalar_one()


def _row_exists(photo_id: int) -> bool:
    with session_scope() as session:
        return session.get(Photo, photo_id) is not None


def _check(client: TestClient) -> dict:
    response = client.post("/api/library/sync/check")
    assert response.status_code == 200
    return response.json()


def _confirm(client: TestClient, sync_id: str) -> dict:
    response = client.post("/api/library/sync/confirm", json={"sync_id": sync_id})
    assert response.status_code == 200
    return response.json()


def test_check_changes_nothing_when_every_file_exists(client: TestClient):
    report = _check(client)
    assert report["removable"] == 0
    assert report["checked"] == 8


def test_removes_rows_of_files_deleted_outside_the_app(client: TestClient, source_dir: Path):
    gone = _photo("dark.jpg")
    kept = _photo("sharp.jpg")
    (source_dir / "dark.jpg").unlink()  # deleted in Finder, never rescanned

    report = _check(client)
    assert report["removable"] == 1
    assert report["by_reason"]["gone"] == 1
    assert _row_exists(gone.id)  # checking alone removes nothing

    assert _confirm(client, report["sync_id"])["removed"] == 1
    assert not _row_exists(gone.id)
    assert _row_exists(kept.id)
    assert (source_dir / "sharp.jpg").exists()


def test_keeps_the_deletion_audit_of_photos_deleted_in_the_app(client: TestClient, source_dir: Path):
    photo = _photo("flat.jpg")
    (source_dir / "flat.jpg").unlink()  # stands in for "moved to Trash by the app"
    with session_scope() as session:
        session.get(Photo, photo.id).is_deleted = True
        session.add(DeletionAudit(photo_id=photo.id, original_path=photo.path, result="SUCCESS"))

    report = _check(client)
    assert report["by_reason"]["deleted_in_app"] == 1
    _confirm(client, report["sync_id"])

    assert not _row_exists(photo.id)
    with session_scope() as session:
        audit = session.execute(select(DeletionAudit).where(DeletionAudit.original_path == photo.path)).scalar_one()
        assert audit.photo_id is None
        assert audit.result == "SUCCESS"


def test_photo_put_back_from_trash_is_left_alone(client: TestClient):
    photo = _photo("bright.jpg")
    with session_scope() as session:
        session.get(Photo, photo.id).is_deleted = True  # file still on disk = restored

    report = _check(client)
    assert report["removable"] == 0
    assert report["restored"] == 1


def test_unplugged_drive_is_never_treated_as_deleted(client: TestClient, source_dir: Path, monkeypatch):
    gone = _photo("dark.jpg")
    (source_dir / "dark.jpg").unlink()
    # Pretend the whole source folder lives on an external disk that isn't mounted.
    monkeypatch.setattr(library_sync, "volume_root", lambda path: "/Volumes/USB")
    monkeypatch.setattr(library_sync.os.path, "ismount", lambda path: False)

    report = _check(client)
    assert report["removable"] == 0
    assert report["unavailable_volumes"] == [{"volume": "/Volumes/USB", "count": 8}]
    assert _row_exists(gone.id)


def test_confirm_skips_a_file_that_came_back_after_the_check(client: TestClient, source_dir: Path, tmp_path: Path):
    photo = _photo("dark.jpg")
    parked = tmp_path / "parked.jpg"
    shutil.move(source_dir / "dark.jpg", parked)
    report = _check(client)
    assert report["removable"] == 1

    shutil.move(parked, source_dir / "dark.jpg")  # e.g. put back before confirming
    result = _confirm(client, report["sync_id"])
    assert result == {"removed": 0, "skipped": 1, "moved": 0, "cache_bytes_freed": 0}
    assert _row_exists(photo.id)


def test_confirm_needs_the_latest_check(client: TestClient, source_dir: Path):
    first = _check(client)["sync_id"]
    _check(client)
    assert client.post("/api/library/sync/confirm", json={"sync_id": first}).status_code == 400
    assert client.post("/api/library/sync/confirm", json={"sync_id": "made-up"}).status_code == 400


def test_duplicate_group_and_shared_cache_survive_for_the_remaining_copy(client: TestClient, source_dir: Path):
    config = client.app.state.config
    shutil.copy(source_dir / "sharp.jpg", source_dir / "sharp_copy.jpg")
    for discovered in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, config, discovered)
    client.post("/api/duplicates/detect")
    original = _photo("sharp.jpg")
    assert original.duplicate_status == "EXACT_DUPLICATE"
    thumbnail = Path(config.thumbnails_dir) / f"{original.sha256}.jpg"
    assert thumbnail.exists()

    (source_dir / "sharp_copy.jpg").unlink()
    _confirm(client, _check(client)["sync_id"])

    survivor = _photo("sharp.jpg")
    assert survivor.duplicate_status == "UNIQUE"
    assert thumbnail.exists()  # same content as the removed copy: still needed


def test_cached_images_of_removed_photos_are_cleaned_up(client: TestClient, source_dir: Path):
    config = client.app.state.config
    photo = _photo("dark.jpg")
    with session_scope() as session:  # no other photo shares its cached images
        assert session.execute(select(Photo.id).where(Photo.sha256 == photo.sha256)).scalars().all() == [photo.id]
    thumbnail = Path(config.thumbnails_dir) / f"{photo.sha256}.jpg"
    assert thumbnail.exists()

    (source_dir / "dark.jpg").unlink()
    result = _confirm(client, _check(client)["sync_id"])
    assert result["cache_bytes_freed"] > 0
    assert not thumbnail.exists()


def test_old_database_is_migrated_with_backup_and_all_audit_rows(tmp_path: Path):
    """Databases from before this feature have deletion_audit.photo_id NOT NULL."""
    db = tmp_path / "keepers.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE photos (id INTEGER PRIMARY KEY, path VARCHAR, filename VARCHAR, directory VARCHAR,
                             extension VARCHAR, file_size INTEGER);
        CREATE TABLE deletion_audit (id INTEGER PRIMARY KEY, photo_id INTEGER NOT NULL REFERENCES photos(id),
                                     original_path VARCHAR NOT NULL, requested_at DATETIME, confirmed_at DATETIME,
                                     result VARCHAR, error_message VARCHAR);
        CREATE INDEX ix_deletion_audit_photo_id ON deletion_audit (photo_id);
        INSERT INTO photos (id, path, filename, directory, extension, file_size) VALUES (1, '/x/a.jpg', 'a.jpg', '/x', '.jpg', 1);
        INSERT INTO deletion_audit (id, photo_id, original_path, requested_at, result)
            VALUES (7, 1, '/x/a.jpg', '2026-01-01 10:00:00', 'SUCCESS');
        """
    )
    conn.close()

    init_engine(db)

    conn = sqlite3.connect(db)
    assert conn.execute("SELECT id, photo_id, original_path, result FROM deletion_audit").fetchall() == [
        (7, 1, "/x/a.jpg", "SUCCESS")
    ]
    assert [c[3] for c in conn.execute("PRAGMA table_info(deletion_audit)") if c[1] == "photo_id"] == [0]
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("DELETE FROM photos WHERE id = 1")
    assert conn.execute("SELECT photo_id FROM deletion_audit").fetchall() == [(None,)]
    conn.close()
    assert len(list(tmp_path.glob("keepers_backup_*.db"))) == 1

    time.sleep(1.1)  # a second start would get a new backup name if it (wrongly) migrated again
    init_engine(db)
    assert len(list(tmp_path.glob("keepers_backup_*.db"))) == 1


def test_failed_migration_leaves_data_untouched_and_blocks_only_sync(tmp_path: Path, monkeypatch):
    """If the rebuild can't copy the rows, nothing changes, the app still starts, and
    only removing rows (which would hit the old NOT NULL link) is refused."""
    db = tmp_path / "keepers.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE deletion_audit (id INTEGER PRIMARY KEY, photo_id INTEGER NOT NULL REFERENCES photos(id),
                                     original_path VARCHAR NOT NULL, requested_at DATETIME, result VARCHAR);
        INSERT INTO deletion_audit (id, photo_id, original_path, requested_at, result)
            VALUES (7, 1, '/x/a.jpg', NULL, 'SUCCESS');
        """
    )
    conn.close()

    engine = init_engine(db)  # must not raise: requested_at NULL violates the new table's NOT NULL

    conn = sqlite3.connect(db)
    assert conn.execute("SELECT id, photo_id, original_path FROM deletion_audit").fetchall() == [(7, 1, "/x/a.jpg")]
    assert [c[3] for c in conn.execute("PRAGMA table_info(deletion_audit)") if c[1] == "photo_id"] == [1]
    assert conn.execute("SELECT name FROM sqlite_master WHERE name LIKE '%__old'").fetchall() == []
    conn.close()

    from app.db.session import audit_tables_ready
    assert audit_tables_ready(engine) is False


def test_cache_removal_refuses_anything_outside_the_cache(tmp_path: Path, source_dir: Path):
    from app.safe_file_operations import remove_cached_image

    cache = tmp_path / "thumbnails"
    cache.mkdir()
    photo = source_dir / "sharp.jpg"
    for target in (photo, cache / ".." / "source_photos" / "sharp.jpg", cache / "notes.txt"):
        with pytest.raises(ValueError):
            remove_cached_image(target, (cache,))
    assert photo.exists()

    cached = cache / "abc.jpg"
    cached.write_bytes(b"x" * 10)
    assert remove_cached_image(cached, (cache,)) == 10
    assert not cached.exists()
    assert remove_cached_image(cached, (cache,)) == 0  # already gone is fine


def test_sync_refused_while_a_scan_runs(client: TestClient, monkeypatch):
    from app.api import routes_library

    monkeypatch.setattr(routes_library.scan_controller, "is_running", lambda: True)
    assert client.post("/api/library/sync/check").status_code == 409


# --- moved files keep their row -----------------------------------------------------------

def _move(source_dir: Path, name: str, to: str) -> Path:
    target = source_dir / to
    target.parent.mkdir(parents=True, exist_ok=True)
    (source_dir / name).rename(target)  # keeps the modification time, like the Finder
    return target


def _mark(photo_id: int) -> None:
    with session_scope() as session:
        photo = session.get(Photo, photo_id)
        photo.review_mark = "KEEP"
        photo.rating = 4


def test_a_moved_photo_keeps_its_entry_and_everything_on_it(client: TestClient, source_dir: Path):
    photo = _photo("sharp.jpg")
    _mark(photo.id)
    new = _move(source_dir, "sharp.jpg", "Event/Alice/sharp.jpg")
    report = _check(client)
    assert report["moved"] == 1 and report["removable"] == 0
    assert report["moved_folders"] == [{"folder": str(new.parent), "count": 1}]
    assert _photo("sharp.jpg").path != str(new)  # the check changes nothing
    result = _confirm(client, report["sync_id"])
    assert result["moved"] == 1 and result["removed"] == 0
    with session_scope() as session:
        moved = session.get(Photo, photo.id)
        assert (moved.path, moved.directory) == (str(new), str(new.parent))
        assert (moved.review_mark, moved.rating, moved.sha256) == ("KEEP", 4, photo.sha256)
    assert _check(client)["moved"] == 0


def test_a_moved_and_renamed_photo_is_known_by_its_content(client: TestClient, source_dir: Path):
    photo = _photo("sharp.jpg")
    new = _move(source_dir, "sharp.jpg", "Event/renamed.jpg")
    report = _check(client)
    assert report["moved"] == 1
    _confirm(client, report["sync_id"])
    with session_scope() as session:
        assert session.get(Photo, photo.id).path == str(new)


def test_moved_and_deleted_are_told_apart(client: TestClient, source_dir: Path):
    kept, gone = _photo("sharp.jpg"), _photo("dark.jpg")
    _move(source_dir, "sharp.jpg", "Event/sharp.jpg")
    (source_dir / "dark.jpg").unlink()
    report = _check(client)
    assert (report["moved"], report["removable"]) == (1, 1)
    assert report["by_reason"]["gone"] == 1
    assert [f["folder"] for f in report["top_folders"]] == [gone.directory]
    _confirm(client, report["sync_id"])
    assert _row_exists(kept.id) and not _row_exists(gone.id)


def test_a_copy_is_not_a_move(client: TestClient, source_dir: Path):
    photo = _photo("sharp.jpg")
    copy = source_dir / "Event" / "sharp.jpg"
    copy.parent.mkdir()
    shutil.copy2(source_dir / "sharp.jpg", copy)  # the original is still there
    report = _check(client)
    assert report["moved"] == 0 and report["removable"] == 0
    assert _photo_at(photo.id) == str(source_dir / "sharp.jpg")


def test_a_photo_on_an_unplugged_drive_is_not_moved_to_a_copy(client: TestClient, source_dir: Path, monkeypatch):
    photo = _photo("sharp.jpg")
    copy = source_dir / "Event" / "sharp.jpg"
    copy.parent.mkdir()
    shutil.copy2(source_dir / "sharp.jpg", copy)
    with session_scope() as session:
        session.get(Photo, photo.id).path = "/Volumes/Unplugged/Fotos/sharp.jpg"
    monkeypatch.setattr(library_sync, "volume_connected", lambda path: not path.startswith("/Volumes/Unplugged"))
    monkeypatch.setattr(library_sync, "volume_root", lambda path: "/Volumes/Unplugged" if path.startswith("/Volumes/Unplugged") else None)
    monkeypatch.setattr(moved_module, "volume_connected", lambda path: not path.startswith("/Volumes/Unplugged"))
    report = _check(client)
    assert report["moved"] == 0
    assert _photo_at(photo.id) == "/Volumes/Unplugged/Fotos/sharp.jpg"


def _photo_at(photo_id: int) -> str:
    with session_scope() as session:
        return session.get(Photo, photo_id).path


def test_a_scan_recognises_a_moved_photo_without_analysing_it_again(client: TestClient, source_dir: Path, monkeypatch):
    photo = _photo("sharp.jpg")
    _mark(photo.id)
    new = _move(source_dir, "sharp.jpg", "Event/sharp.jpg")
    finder = MovedPhotos()
    discovered = next(d for d in discover_images(str(source_dir)) if d.path == str(new))
    monkeypatch.setattr(pipeline, "analyze_file", lambda *a, **k: pytest.fail("analysed again"))
    with session_scope() as session:
        assert pipeline.check_needs_processing(session, discovered, finder) is False
    with session_scope() as session:
        moved = session.get(Photo, photo.id)
        assert moved.path == str(new) and moved.review_mark == "KEEP" and not moved.is_missing


def test_a_new_entry_gets_the_verdict_given_on_the_same_picture(client: TestClient, source_dir: Path):
    photo = _photo("sharp.jpg")
    with session_scope() as session:
        tag_decisions.set_blur_verdict(session, session.get(Photo, photo.id), "SOFT")
    report_gone = source_dir / "sharp.jpg"
    keep = report_gone.read_bytes()
    report_gone.unlink()
    report = _check(client)
    _confirm(client, report["sync_id"])  # really gone: the entry goes
    assert not _row_exists(photo.id)
    report_gone.write_bytes(keep)  # back, as a new file
    with session_scope() as session:
        discovered = next(d for d in discover_images(str(source_dir)) if d.filename == "sharp.jpg")
        process_file(session, client.app.state.config, discovered)
    assert _photo("sharp.jpg").blur_verdict == "SOFT"
