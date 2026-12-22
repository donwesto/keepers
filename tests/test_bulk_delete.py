"""Mass-delete review + confirm flow (spec section 19: batch deletion is only
permitted with "a separate review screen listing every selected file and an
explicit final confirmation").

Same safety bar as the single-photo delete flow: request is read-only,
confirm re-validates every file individually right before moving it, and a
server-side cooldown blocks a confirm arriving implausibly soon after its
request. Per spec section 32, only the one test that actually performs a
successful bulk delete may leave files moved from their original location.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api.routes_photos import (
    MAX_BULK_PHOTOS,
    BulkDeleteConfirmBody,
    BulkDeleteRequestBody,
    bulk_delete_confirm,
    bulk_delete_request,
)
from app.config import AppConfig
from app.db.crud import get_photo_by_path
from app.db.models import DeletionAudit, Photo
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file

CONFIRM_COOLDOWN = 0.35


def _scan(source_dir: Path, app_config: AppConfig) -> None:
    for discovered in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, app_config, discovered)


@pytest.fixture
def configured(source_dir: Path, app_config: AppConfig) -> tuple[Path, AppConfig]:
    app_config.source_directories = [str(source_dir)]
    _scan(source_dir, app_config)
    return source_dir, app_config


def _ids(session, source_dir, names):
    return [get_photo_by_path(session, str(source_dir / n)).id for n in names]


def test_bulk_delete_request_is_read_only_and_lists_every_file(configured, snapshot_dir):
    source_dir, app_config = configured
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        ids = _ids(session, source_dir, ["sharp.jpg", "normal.jpg", "dark.jpg"])
        result = bulk_delete_request(BulkDeleteRequestBody(photo_ids=ids), session=session, config=app_config)

    assert result["total_count"] == 3
    assert {item["photo_id"] for item in result["items"]} == set(ids)
    assert all("path" in item and "file_size" in item and "filename" in item for item in result["items"])
    assert "3" in result["confirmation_label"]

    assert before == snapshot_dir(source_dir), "the review screen must never touch a file"


def test_bulk_delete_confirm_without_prior_request_is_rejected(configured, snapshot_dir):
    source_dir, app_config = configured
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        with pytest.raises(HTTPException) as exc_info:
            bulk_delete_confirm(BulkDeleteConfirmBody(batch_id="not-a-real-batch"), session=session, config=app_config)
        assert exc_info.value.status_code == 400

    assert before == snapshot_dir(source_dir)


def test_bulk_delete_confirm_too_fast_is_rejected(configured, snapshot_dir):
    source_dir, app_config = configured
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        ids = _ids(session, source_dir, ["sharp.jpg", "normal.jpg"])
        req = bulk_delete_request(BulkDeleteRequestBody(photo_ids=ids), session=session, config=app_config)
        with pytest.raises(HTTPException) as exc_info:
            bulk_delete_confirm(BulkDeleteConfirmBody(batch_id=req["batch_id"]), session=session, config=app_config)
        assert exc_info.value.status_code == 429

    assert before == snapshot_dir(source_dir)

    with session_scope() as session:
        for name in ["sharp.jpg", "normal.jpg"]:
            photo = get_photo_by_path(session, str(source_dir / name))
            assert photo.is_deleted is False


def test_bulk_delete_confirm_rejects_photo_that_left_configured_roots(configured, snapshot_dir):
    source_dir, app_config = configured

    with session_scope() as session:
        ids = _ids(session, source_dir, ["sharp.jpg", "normal.jpg"])
        req = bulk_delete_request(BulkDeleteRequestBody(photo_ids=ids), session=session, config=app_config)

    before = snapshot_dir(source_dir)
    app_config.source_directories = []  # simulate the directory being removed from config mid-flow
    time.sleep(CONFIRM_COOLDOWN)

    with session_scope() as session:
        result = bulk_delete_confirm(BulkDeleteConfirmBody(batch_id=req["batch_id"]), session=session, config=app_config)

    assert result["succeeded"] == []
    assert len(result["failed"]) == 2
    assert before == snapshot_dir(source_dir)


def test_bulk_delete_confirm_moves_files_to_trash(configured):
    """The one test in this suite permitted to actually move files out of the
    source directory (spec section 32)."""
    source_dir, app_config = configured
    target_names = ["blurred.jpg", "flat.jpg"]

    with session_scope() as session:
        ids = _ids(session, source_dir, target_names)
        req = bulk_delete_request(BulkDeleteRequestBody(photo_ids=ids), session=session, config=app_config)

    time.sleep(CONFIRM_COOLDOWN)

    with session_scope() as session:
        result = bulk_delete_confirm(BulkDeleteConfirmBody(batch_id=req["batch_id"]), session=session, config=app_config)

    assert sorted(result["succeeded"]) == sorted(ids)
    assert result["failed"] == []

    for name in target_names:
        assert not (source_dir / name).exists()

    # Every other file must be completely untouched.
    for other in ["sharp.jpg", "dark.jpg", "bright.jpg", "normal.jpg", "corrupt.jpg"]:
        assert (source_dir / other).exists()
    assert (source_dir / "subdir" / "nested.png").exists()

    with session_scope() as session:
        audits = session.query(DeletionAudit).filter(DeletionAudit.batch_id == req["batch_id"]).all()
        assert len(audits) == 2
        assert all(a.result == "SUCCESS" for a in audits)
        for name in target_names:
            photo = get_photo_by_path(session, str(source_dir / name))
            assert photo.is_deleted is True


def test_bulk_delete_partial_failure_does_not_block_other_deletions(configured):
    source_dir, app_config = configured
    target = source_dir / "flat.jpg"

    with session_scope() as session:
        ids = _ids(session, source_dir, ["sharp.jpg", "flat.jpg"])
        req = bulk_delete_request(BulkDeleteRequestBody(photo_ids=ids), session=session, config=app_config)

    # Simulate the file vanishing externally between request and confirm.
    target.unlink()
    time.sleep(CONFIRM_COOLDOWN)

    with session_scope() as session:
        result = bulk_delete_confirm(BulkDeleteConfirmBody(batch_id=req["batch_id"]), session=session, config=app_config)

    with session_scope() as session:
        sharp_id = get_photo_by_path(session, str(source_dir / "sharp.jpg")).id
    assert sharp_id in result["succeeded"]
    assert len(result["failed"]) == 1
    assert not (source_dir / "sharp.jpg").exists()


def test_bulk_delete_rejects_empty_or_oversized_selection(configured):
    source_dir, app_config = configured
    with session_scope() as session:
        with pytest.raises(HTTPException) as exc_info:
            bulk_delete_request(BulkDeleteRequestBody(photo_ids=[]), session=session, config=app_config)
        assert exc_info.value.status_code == 400

        with pytest.raises(HTTPException) as exc_info:
            bulk_delete_request(
                BulkDeleteRequestBody(photo_ids=list(range(1, MAX_BULK_PHOTOS + 2))), session=session, config=app_config
            )
        assert exc_info.value.status_code == 400
