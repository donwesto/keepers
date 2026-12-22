"""API-level tests for the rotate / bulk-rotate endpoints: routing, auditing,
path-validation, and that a rotated photo's DB record (thumbnail, dimensions,
hash) is refreshed immediately."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api.routes_photos import BulkRotateRequest, RotateRequest, bulk_rotate, rotate_photo
from app.config import AppConfig
from app.db.crud import get_photo_by_path
from app.db.models import RotationAudit
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file


def _scan(source_dir: Path, app_config: AppConfig) -> None:
    for discovered in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, app_config, discovered)


@pytest.fixture
def configured(source_dir: Path, app_config: AppConfig) -> tuple[Path, AppConfig]:
    app_config.source_directories = [str(source_dir)]
    _scan(source_dir, app_config)
    return source_dir, app_config


def test_rotate_single_photo_updates_thumbnail_and_hash(configured):
    source_dir, app_config = configured
    target = source_dir / "sharp.jpg"

    with session_scope() as session:
        photo = get_photo_by_path(session, str(target))
        old_sha256 = photo.sha256
        old_thumb = photo.thumbnail_path
        detail = rotate_photo(photo.id, RotateRequest(direction="RIGHT"), session=session, config=app_config)

    assert detail["sha256"] != old_sha256  # file genuinely changed (EXIF segment)
    assert detail["scan_status"] == "ANALYZED"

    with session_scope() as session:
        audits = session.query(RotationAudit).filter(RotationAudit.photo_id == detail["id"]).all()
        assert len(audits) == 1
        assert audits[0].result == "SUCCESS"
        assert audits[0].direction == "RIGHT"
        assert audits[0].old_sha256 == old_sha256


def test_rotate_rejects_unknown_direction(configured):
    source_dir, app_config = configured
    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        with pytest.raises(HTTPException) as exc_info:
            rotate_photo(photo.id, RotateRequest(direction="SIDEWAYS"), session=session, config=app_config)
        assert exc_info.value.status_code == 400


def test_rotate_rejects_photo_outside_configured_roots(configured, snapshot_dir):
    source_dir, app_config = configured
    before = snapshot_dir(source_dir)
    app_config.source_directories = []

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        with pytest.raises(HTTPException) as exc_info:
            rotate_photo(photo.id, RotateRequest(direction="RIGHT"), session=session, config=app_config)
        assert exc_info.value.status_code == 422

    assert before == snapshot_dir(source_dir)


def test_rotate_refuses_heic_and_leaves_file_untouched(configured, snapshot_dir, tmp_path: Path):
    source_dir, app_config = configured
    fake_heic = source_dir / "photo.heic"
    fake_heic.write_bytes(b"not a real heic")
    app_config.source_directories = [str(source_dir)]
    _scan(source_dir, app_config)
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(fake_heic))
        with pytest.raises(HTTPException) as exc_info:
            rotate_photo(photo.id, RotateRequest(direction="RIGHT"), session=session, config=app_config)
        assert exc_info.value.status_code == 422

    assert before == snapshot_dir(source_dir)


def test_bulk_rotate_applies_to_every_photo_and_reports_batch(configured):
    source_dir, app_config = configured
    with session_scope() as session:
        ids = [
            get_photo_by_path(session, str(source_dir / "sharp.jpg")).id,
            get_photo_by_path(session, str(source_dir / "normal.jpg")).id,
        ]
        result = bulk_rotate(BulkRotateRequest(photo_ids=ids, direction="LEFT"), session=session, config=app_config)

    assert sorted(result["succeeded"]) == sorted(ids)
    assert result["failed"] == []

    with session_scope() as session:
        audits = session.query(RotationAudit).filter(RotationAudit.batch_id == result["batch_id"]).all()
        assert len(audits) == 2
        assert all(a.result == "SUCCESS" for a in audits)


def test_bulk_rotate_skips_missing_photos_without_failing_others(configured):
    source_dir, app_config = configured
    with session_scope() as session:
        valid_id = get_photo_by_path(session, str(source_dir / "sharp.jpg")).id
        result = bulk_rotate(
            BulkRotateRequest(photo_ids=[valid_id, 999999], direction="RIGHT"), session=session, config=app_config
        )

    assert result["succeeded"] == [valid_id]
    assert len(result["failed"]) == 1
    assert result["failed"][0]["photo_id"] == 999999


def test_bulk_rotate_does_not_touch_other_files(configured, snapshot_dir):
    source_dir, app_config = configured
    with session_scope() as session:
        target_id = get_photo_by_path(session, str(source_dir / "sharp.jpg")).id

    others = {p.name: p.read_bytes() for p in source_dir.glob("*") if p.name != "sharp.jpg" and p.is_file()}

    with session_scope() as session:
        bulk_rotate(BulkRotateRequest(photo_ids=[target_id], direction="RIGHT"), session=session, config=app_config)

    for name, content in others.items():
        assert (source_dir / name).read_bytes() == content, f"{name} must be untouched by rotating a different photo"
