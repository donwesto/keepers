from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
import pytest

from app.api.routes_photos import (
    BulkIdsRequest,
    BulkQualityUpdateRequest,
    bulk_reset_quality,
    bulk_update_quality,
)
from app.config import AppConfig
from app.db.crud import get_photo_by_path
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file


def _scan(source_dir: Path, app_config: AppConfig) -> None:
    for discovered in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, app_config, discovered)


@pytest.fixture
def configured(source_dir: Path, app_config: AppConfig) -> tuple[Path, AppConfig]:
    _scan(source_dir, app_config)
    return source_dir, app_config


def test_bulk_update_sets_manual_label_on_every_photo(configured):
    source_dir, _ = configured
    with session_scope() as session:
        ids = [
            get_photo_by_path(session, str(source_dir / "sharp.jpg")).id,
            get_photo_by_path(session, str(source_dir / "dark.jpg")).id,
            get_photo_by_path(session, str(source_dir / "flat.jpg")).id,
        ]
        result = bulk_update_quality(
            BulkQualityUpdateRequest(photo_ids=ids, quality_label="poor", notes="cleanup pass"),
            session=session,
        )
        assert sorted(result["updated"]) == sorted(ids)
        assert result["skipped"] == []

    with session_scope() as session:
        for path in ["sharp.jpg", "dark.jpg", "flat.jpg"]:
            photo = get_photo_by_path(session, str(source_dir / path))
            assert photo.effective_quality_label == "POOR"
            assert photo.is_manual_override is True
            assert photo.manual_label.notes == "cleanup pass"


def test_bulk_update_skips_unknown_or_deleted_photos(configured):
    source_dir, app_config = configured
    with session_scope() as session:
        valid_id = get_photo_by_path(session, str(source_dir / "sharp.jpg")).id
        result = bulk_update_quality(
            BulkQualityUpdateRequest(photo_ids=[valid_id, 999999], quality_label="GOOD"),
            session=session,
        )
        assert result["updated"] == [valid_id]
        assert result["skipped"] == [999999]


def test_bulk_update_rejects_invalid_label(configured):
    source_dir, _ = configured
    with session_scope() as session:
        valid_id = get_photo_by_path(session, str(source_dir / "sharp.jpg")).id
        with pytest.raises(HTTPException) as exc_info:
            bulk_update_quality(
                BulkQualityUpdateRequest(photo_ids=[valid_id], quality_label="NOT_A_LABEL"),
                session=session,
            )
        assert exc_info.value.status_code == 400


def test_bulk_reset_clears_manual_overrides(configured):
    source_dir, _ = configured
    with session_scope() as session:
        ids = [
            get_photo_by_path(session, str(source_dir / "sharp.jpg")).id,
            get_photo_by_path(session, str(source_dir / "dark.jpg")).id,
        ]
        bulk_update_quality(BulkQualityUpdateRequest(photo_ids=ids, quality_label="EXCELLENT"), session=session)

    with session_scope() as session:
        result = bulk_reset_quality(BulkIdsRequest(photo_ids=ids), session=session)
        assert sorted(result["updated"]) == sorted(ids)

    with session_scope() as session:
        for path in ["sharp.jpg", "dark.jpg"]:
            photo = get_photo_by_path(session, str(source_dir / path))
            assert photo.is_manual_override is False


def test_bulk_update_does_not_touch_source_files(configured, snapshot_dir):
    source_dir, _ = configured
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        ids = [
            get_photo_by_path(session, str(source_dir / "sharp.jpg")).id,
            get_photo_by_path(session, str(source_dir / "normal.jpg")).id,
        ]
        bulk_update_quality(BulkQualityUpdateRequest(photo_ids=ids, quality_label="REVIEW"), session=session)
        bulk_reset_quality(BulkIdsRequest(photo_ids=ids), session=session)

    after = snapshot_dir(source_dir)
    assert before == after
