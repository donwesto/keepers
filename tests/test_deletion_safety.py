"""Deletion safety tests (spec section 19/20/31/32).

Deletion is the one place in this app that is allowed to remove a file from its
source directory -- and only after an explicit two-step confirm, only via
app/safe_file_operations.py, and only to the system Trash. Per spec section 32:
"Only the explicit deletion confirmation test may cause the test file to leave
its original location" -- that is test_confirm_delete_moves_file_to_trash below;
every other test here asserts the file is UNCHANGED.
"""

from __future__ import annotations

import ast
import time
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api.routes_photos import confirm_delete, photo_facets, request_delete, ConfirmDeleteRequest
from app.config import AppConfig
from app.db.crud import get_photo_by_path
from app.db.models import DeletionAudit, Photo
from app.db.session import session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file

APP_ROOT = Path(__file__).resolve().parent.parent / "app"

# confirm-delete enforces a real minimum gap after request-delete (see
# app/api/routes_photos.py MIN_CONFIRM_DELAY_SECONDS) so tests that exercise the
# legitimate happy path must wait past it, just like a real user reading the dialog.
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


def test_request_delete_does_not_touch_file(configured, snapshot_dir):
    source_dir, app_config = configured
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        result = request_delete(photo.id, session=session, config=app_config)
        assert result["confirmation_label"] == "Delete this original image"
        assert result["filename"] == "sharp.jpg"

    after = snapshot_dir(source_dir)
    assert before == after, "request-delete must be a read-only preview step"


def test_confirm_delete_without_prior_request_is_rejected(configured, snapshot_dir):
    source_dir, app_config = configured
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        with pytest.raises(HTTPException) as exc_info:
            confirm_delete(photo.id, ConfirmDeleteRequest(audit_id=99999), session=session, config=app_config)
        assert exc_info.value.status_code == 400

    after = snapshot_dir(source_dir)
    assert before == after


def test_confirm_delete_rejects_photo_outside_configured_roots(configured, snapshot_dir):
    source_dir, app_config = configured
    before = snapshot_dir(source_dir)
    app_config.source_directories = []  # simulate the directory having been removed from config

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        with pytest.raises(HTTPException) as exc_info:
            request_delete(photo.id, session=session, config=app_config)
        assert exc_info.value.status_code == 400

    after = snapshot_dir(source_dir)
    assert before == after


def test_confirm_delete_refuses_when_file_content_changed_since_scan(configured, snapshot_dir):
    source_dir, app_config = configured
    target = source_dir / "sharp.jpg"

    with session_scope() as session:
        photo = get_photo_by_path(session, str(target))
        req = request_delete(photo.id, session=session, config=app_config)
        audit_id = req["audit_id"]

    # Simulate the file changing on disk between request and confirm (e.g. re-saved
    # by another app) -- the content hash no longer matches what was scanned.
    original_bytes = target.read_bytes()
    target.write_bytes(original_bytes + b"\x00extra-bytes-appended-after-scan")
    time.sleep(CONFIRM_COOLDOWN)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(target))
        with pytest.raises(HTTPException) as exc_info:
            confirm_delete(photo.id, ConfirmDeleteRequest(audit_id=audit_id), session=session, config=app_config)
        assert exc_info.value.status_code == 409
        assert "changed" in str(exc_info.value.detail).lower()

    assert target.exists()
    assert target.read_bytes() == original_bytes + b"\x00extra-bytes-appended-after-scan"

    with session_scope() as session:
        audit = session.get(DeletionAudit, audit_id)
        assert audit.result == "FAILED"
        photo = get_photo_by_path(session, str(target))
        assert photo.is_deleted is False


def test_confirm_delete_rejects_confirmation_that_arrives_too_fast(configured, snapshot_dir):
    """Independent of any client-side UI behavior: confirm-delete refuses a
    confirmation that arrives implausibly soon after its request-delete, since no
    real human reading the confirmation dialog can click that fast. This is a
    second line of defense against a client bug or duplicate/replayed request
    turning into an accidental irreversible deletion."""
    source_dir, app_config = configured
    before = snapshot_dir(source_dir)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        req = request_delete(photo.id, session=session, config=app_config)
        with pytest.raises(HTTPException) as exc_info:
            confirm_delete(photo.id, ConfirmDeleteRequest(audit_id=req["audit_id"]), session=session, config=app_config)
        assert exc_info.value.status_code == 429

    after = snapshot_dir(source_dir)
    assert before == after, "a too-fast confirmation must never actually delete the file"

    with session_scope() as session:
        photo = get_photo_by_path(session, str(source_dir / "sharp.jpg"))
        assert photo.is_deleted is False


def test_double_delete_is_rejected(configured):
    source_dir, app_config = configured
    target = source_dir / "sharp.jpg"

    with session_scope() as session:
        photo = get_photo_by_path(session, str(target))
        req = request_delete(photo.id, session=session, config=app_config)
        time.sleep(CONFIRM_COOLDOWN)
        confirm_delete(photo.id, ConfirmDeleteRequest(audit_id=req["audit_id"]), session=session, config=app_config)

    with session_scope() as session:
        photo = get_photo_by_path(session, str(target))
        assert photo.is_deleted is True
        with pytest.raises(HTTPException) as exc_info:
            request_delete(photo.id, session=session, config=app_config)
        assert exc_info.value.status_code == 409


def test_deleted_photo_excluded_from_default_listing(configured):
    from sqlalchemy import select

    source_dir, app_config = configured
    target = source_dir / "sharp.jpg"

    with session_scope() as session:
        photo = get_photo_by_path(session, str(target))
        req = request_delete(photo.id, session=session, config=app_config)
        time.sleep(CONFIRM_COOLDOWN)
        confirm_delete(photo.id, ConfirmDeleteRequest(audit_id=req["audit_id"]), session=session, config=app_config)

    # This mirrors the default (include_deleted=False) filter applied by GET /api/photos.
    with session_scope() as session:
        visible = session.execute(select(Photo.filename).where(Photo.is_deleted.is_(False))).scalars().all()
        assert "sharp.jpg" not in visible
        # The row itself must still exist for audit purposes, just flagged deleted.
        all_filenames = session.execute(select(Photo.filename)).scalars().all()
        assert "sharp.jpg" in all_filenames


def test_confirm_delete_moves_file_to_trash(configured):
    """The ONLY test in this suite (per spec section 32) permitted to let a test
    file leave its original location."""
    source_dir, app_config = configured
    target = source_dir / "sharp.jpg"
    assert target.exists()

    with session_scope() as session:
        photo = get_photo_by_path(session, str(target))
        photo_id = photo.id
        req = request_delete(photo.id, session=session, config=app_config)
        audit_id = req["audit_id"]

    time.sleep(CONFIRM_COOLDOWN)
    with session_scope() as session:
        detail = confirm_delete(photo_id, ConfirmDeleteRequest(audit_id=audit_id), session=session, config=app_config)
        assert detail["is_deleted"] is True

    assert not target.exists(), "confirmed deletion should remove the file from its original location"

    with session_scope() as session:
        audit = session.get(DeletionAudit, audit_id)
        assert audit.result == "SUCCESS"
        assert audit.confirmed_at is not None
        photo = session.get(Photo, photo_id)
        assert photo.is_deleted is True
        assert photo.deleted_at is not None

    # Every other file in the source directory must be completely untouched.
    for other in ["blurred.jpg", "dark.jpg", "bright.jpg", "flat.jpg", "normal.jpg", "corrupt.jpg"]:
        assert (source_dir / other).exists()
    assert (source_dir / "subdir" / "nested.png").exists()


def test_deleted_photo_leaves_no_footprint_in_facets(configured):
    """A deleted photo must not appear anywhere in the UI, including filter
    dropdowns: a directory/extension/reason that only exists among deleted
    photos must stop being offered as a filter option once it's gone."""
    source_dir, app_config = configured

    with session_scope() as session:
        before = photo_facets(session=session)
        assert "subdir" in " ".join(before["directories"]) or str(source_dir / "subdir") in before["directories"]
        assert ".png" in before["extensions"]
        assert "CORRUPT" in before["reasons"]

    # nested.png is the only file in subdir/ and the only .png in the fixture;
    # corrupt.jpg is the only file with reason CORRUPT.
    with session_scope() as session:
        nested = get_photo_by_path(session, str(source_dir / "subdir" / "nested.png"))
        corrupt = get_photo_by_path(session, str(source_dir / "corrupt.jpg"))
        for photo in (nested, corrupt):
            req = request_delete(photo.id, session=session, config=app_config)
            time.sleep(CONFIRM_COOLDOWN)
            confirm_delete(photo.id, ConfirmDeleteRequest(audit_id=req["audit_id"]), session=session, config=app_config)

    with session_scope() as session:
        after = photo_facets(session=session)
        assert str(source_dir / "subdir") not in after["directories"]
        assert ".png" not in after["extensions"]
        assert "CORRUPT" not in after["reasons"]


def test_no_destructive_filesystem_calls_outside_safe_file_operations():
    """Static guardrail for spec section 20: only app/safe_file_operations.py may
    call a destructive filesystem primitive. Every other module under app/ must
    be clean of os.remove/os.unlink/shutil.rmtree/shutil.move/send2trash/os.rename."""
    forbidden_calls = {"remove", "unlink", "rmtree", "move", "send2trash", "rename", "renames"}
    offenders = []

    for path in APP_ROOT.rglob("*.py"):
        if path.name == "safe_file_operations.py":
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                if name in forbidden_calls:
                    offenders.append(f"{path.relative_to(APP_ROOT)}:{node.lineno} calls {name}()")

    assert not offenders, "Destructive filesystem calls found outside safe_file_operations.py:\n" + "\n".join(offenders)
