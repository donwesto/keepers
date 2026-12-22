"""Data-safety tests (spec section 20, 32): no automated code path may ever
modify, rename, move, or delete an original source file.

Deletion itself isn't implemented until Phase 5 (and will get its own dedicated
tests then, using send2trash against disposable copies). Everything tested here
is the read-only surface that exists in Phase 1+2: discovery, hashing,
thumbnailing, technical analysis, manual labeling, filtering/sorting, restart.
"""

from __future__ import annotations

from pathlib import Path

from app.config import AppConfig
from app.db.crud import get_photo_by_path, reset_manual_label, set_manual_label
from app.db.models import Photo
from app.db.session import init_engine, session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file


def _run_full_scan(source_dir: Path, app_config: AppConfig) -> None:
    for discovered in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, app_config, discovered)


def test_scanning_and_analysis_do_not_modify_source_files(source_dir: Path, app_config: AppConfig, snapshot_dir):
    before = snapshot_dir(source_dir)
    _run_full_scan(source_dir, app_config)
    after = snapshot_dir(source_dir)
    assert before == after, "scanning/analysis must never add, remove, or modify files in the source directory"


def test_thumbnails_are_written_only_to_app_support_dir(source_dir: Path, app_config: AppConfig, snapshot_dir):
    before = snapshot_dir(source_dir)
    _run_full_scan(source_dir, app_config)
    after = snapshot_dir(source_dir)
    assert before == after

    thumbnails = list(app_config.thumbnails_dir.glob("*.jpg"))
    assert len(thumbnails) > 0, "expected thumbnails to be generated into the app-support cache"


def test_manual_labeling_does_not_touch_source_files(source_dir: Path, app_config: AppConfig, snapshot_dir):
    _run_full_scan(source_dir, app_config)
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        set_manual_label(session, photo, "GOOD", notes="looks fine to me")

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        assert photo.effective_quality_label == "GOOD"
        assert photo.is_manual_override is True
        reset_manual_label(session, photo)
        assert photo.is_manual_override is False

    after = snapshot_dir(source_dir)
    assert before == after


def test_filtering_and_sorting_do_not_touch_source_files(source_dir: Path, app_config: AppConfig, snapshot_dir):
    _run_full_scan(source_dir, app_config)
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        from sqlalchemy import select

        session.execute(select(Photo).where(Photo.effective_quality_label == "POOR").order_by(Photo.filename)).all()
        session.execute(select(Photo).order_by(Photo.file_size.desc())).all()

    after = snapshot_dir(source_dir)
    assert before == after


def test_reanalyzing_does_not_modify_source_files(source_dir: Path, app_config: AppConfig, snapshot_dir):
    _run_full_scan(source_dir, app_config)
    before = snapshot_dir(source_dir)

    # Force every photo to be re-processed even though nothing changed on disk.
    with session_scope() as session:
        session.query(Photo).update({Photo.scan_status: "PENDING"})

    _run_full_scan(source_dir, app_config)
    after = snapshot_dir(source_dir)
    assert before == after


def test_duplicate_hash_computation_does_not_modify_source_files(source_dir: Path, app_config: AppConfig, snapshot_dir):
    before = snapshot_dir(source_dir)
    _run_full_scan(source_dir, app_config)
    # Re-hashing (as duplicate detection would do) is read-only.
    _run_full_scan(source_dir, app_config)
    after = snapshot_dir(source_dir)
    assert before == after


def test_restart_does_not_modify_source_files_and_preserves_data(source_dir: Path, app_config: AppConfig, snapshot_dir):
    before = snapshot_dir(source_dir)
    _run_full_scan(source_dir, app_config)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        set_manual_label(session, photo, "EXCELLENT")

    # Simulate an app restart: re-point the engine at the same on-disk database file.
    init_engine(app_config.db_path)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        assert photo is not None
        assert photo.effective_quality_label == "EXCELLENT"
        assert photo.is_manual_override is True

    _run_full_scan(source_dir, app_config)  # a post-restart rescan should skip unchanged, already-analyzed files
    after = snapshot_dir(source_dir)
    assert before == after


def test_startup_does_not_modify_source_files(source_dir: Path, tmp_path: Path, snapshot_dir, monkeypatch):
    before = snapshot_dir(source_dir)

    app_support = tmp_path / "startup_app_support"
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(app_support))

    from fastapi.testclient import TestClient

    from app.main import app as fastapi_app

    with TestClient(fastapi_app) as client:
        response = client.get("/api/photos/stats")
        assert response.status_code == 200

    after = snapshot_dir(source_dir)
    assert before == after
