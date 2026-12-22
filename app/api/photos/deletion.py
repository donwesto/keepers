"""Deleting photos (moving the originals to the Trash), one or a selection, each in two
steps: request, then confirm."""

from __future__ import annotations

import datetime
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import safe_file_operations
from app.api.photos.common import (
    MAX_BULK_PHOTOS,
    MIN_CONFIRM_DELAY_SECONDS,
    _assert_within_configured_roots,
    _detail,
    _thumbnail_url,
    logger,
)
from app.config import AppConfig
from app.db.models import DeletionAudit, Photo
from app.deps import get_config, get_session
from app.scanner.duplicate_detection import refresh_group_after_removal
from app.scanner.hashing import sha256_of_file

router = APIRouter(prefix="/api/photos", tags=["photos"])


@router.post("/{photo_id}/request-delete")
def request_delete(photo_id: int, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Step 1 of 2. Never touches the file. Returns the details the UI must show
    in a confirmation dialog (spec section 19) and records a PENDING audit row
    that confirm-delete must reference."""
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    if photo.is_deleted:
        raise HTTPException(409, "Photo has already been deleted")
    _assert_within_configured_roots(photo, config)

    audit = DeletionAudit(photo_id=photo.id, original_path=photo.path, result="PENDING")
    session.add(audit)
    session.flush()

    return {
        "audit_id": audit.id,
        "photo_id": photo.id,
        "filename": photo.filename,
        "path": photo.path,
        "file_size": photo.file_size,
        "thumbnail_url": _thumbnail_url(photo),
        "review_mark": photo.review_mark,
        "confirmation_label": "Delete this original image",
    }


class ConfirmDeleteRequest(BaseModel):
    audit_id: int


@router.post("/{photo_id}/confirm-delete")
def confirm_delete(
    photo_id: int,
    body: ConfirmDeleteRequest,
    session: Session = Depends(get_session),
    config: AppConfig = Depends(get_config),
):
    """Step 2 of 2. The only path in this app that can remove an original file,
    and only for a specific request-delete audit row, on a photo whose identity
    (path + content hash) still matches what's in the database right now."""
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    if photo.is_deleted:
        raise HTTPException(409, "Photo has already been deleted")

    audit = session.get(DeletionAudit, body.audit_id)
    if audit is None or audit.photo_id != photo.id or audit.result != "PENDING":
        raise HTTPException(400, "No matching pending deletion request; call request-delete first")

    # Server-side confirmation cooldown, independent of any client-side UI behavior:
    # a genuine human reading the confirmation dialog and clicking cannot do so this
    # fast. This is a second, unconditional line of defense against a confirm-delete
    # call arriving immediately after its request-delete (e.g. a client bug, a
    # double-submitted request) turning into an accidental irreversible deletion.
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    elapsed = (now - audit.requested_at).total_seconds() if audit.requested_at else 999
    if elapsed < MIN_CONFIRM_DELAY_SECONDS:
        raise HTTPException(
            429,
            "Please wait a moment before confirming this deletion (safety cooldown).",
        )

    _assert_within_configured_roots(photo, config)

    # Re-validate the file on disk still corresponds to this database record
    # immediately before moving it (spec section 31): same path, same content.
    current_path = Path(photo.path)
    if not current_path.exists():
        audit.result = "FAILED"
        audit.error_message = "File no longer exists at the recorded path"
        audit.confirmed_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        raise HTTPException(409, audit.error_message)

    if photo.sha256:
        try:
            current_hash = sha256_of_file(str(current_path))
        except Exception as exc:  # noqa: BLE001
            audit.result = "FAILED"
            audit.error_message = f"Could not re-verify file before deletion: {exc}"
            audit.confirmed_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            raise HTTPException(409, audit.error_message) from exc
        if current_hash != photo.sha256:
            audit.result = "FAILED"
            audit.error_message = "File content has changed since it was last scanned; refusing to delete"
            audit.confirmed_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            raise HTTPException(409, audit.error_message)

    result = safe_file_operations.move_file_to_trash(str(current_path))
    audit.confirmed_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    if not result.success:
        audit.result = "FAILED"
        audit.error_message = result.error_message
        logger.warning("Deletion failed for photo %s: %s", photo.id, result.error_message)
        raise HTTPException(500, f"Failed to move file to Trash: {result.error_message}")

    audit.result = "SUCCESS"
    photo.is_deleted = True
    photo.deleted_at = audit.confirmed_at
    refresh_group_after_removal(session, photo.duplicate_group_id)
    if photo.bw_group_id != photo.duplicate_group_id:
        refresh_group_after_removal(session, photo.bw_group_id)
    session.flush()
    logger.info("Photo %s deleted (moved to Trash): %s", photo.id, current_path)

    return _detail(photo)


# --- Bulk delete ---------------------------------------------------------------
# Per spec section 19: batch deletion is only permitted with "a separate review
# screen listing every selected file and an explicit final confirmation." The
# review screen is /request (read-only, lists every file); the one final
# confirmation is /confirm. Both still funnel through safe_file_operations.py
# and DeletionAudit per-photo, exactly like the single-photo flow, just tagged
# with a shared batch_id.

class BulkDeleteRequestBody(BaseModel):
    photo_ids: list[int]


@router.post("/bulk-delete/request")
def bulk_delete_request(body: BulkDeleteRequestBody, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Read-only. Returns the full review-screen listing (thumbnail, filename,
    path, size for every photo) plus a batch_id that bulk-delete/confirm must
    reference. Never touches a file."""
    if not body.photo_ids:
        raise HTTPException(400, "photo_ids must not be empty")
    if len(body.photo_ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"Cannot bulk-delete more than {MAX_BULK_PHOTOS} photos at once")

    batch_id = str(uuid.uuid4())
    items = []
    skipped = []
    total_size = 0
    for photo_id in body.photo_ids:
        photo = session.get(Photo, photo_id)
        if photo is None or photo.is_deleted:
            skipped.append(photo_id)
            continue
        try:
            _assert_within_configured_roots(photo, config)
        except HTTPException:
            skipped.append(photo_id)
            continue
        session.add(DeletionAudit(photo_id=photo.id, original_path=photo.path, result="PENDING", batch_id=batch_id))
        items.append({
            "photo_id": photo.id,
            "filename": photo.filename,
            "path": photo.path,
            "file_size": photo.file_size,
            "thumbnail_url": _thumbnail_url(photo),
            "review_mark": photo.review_mark,
        })
        total_size += photo.file_size or 0

    session.flush()
    return {
        "batch_id": batch_id,
        "items": items,
        "skipped": skipped,
        "total_count": len(items),
        "total_size": total_size,
        "keep_marked_count": sum(1 for item in items if item["review_mark"] == "KEEP"),
        "confirmation_label": f"Delete these {len(items)} original images",
    }


class BulkDeleteConfirmBody(BaseModel):
    batch_id: str


@router.post("/bulk-delete/confirm")
def bulk_delete_confirm(body: BulkDeleteConfirmBody, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """The only endpoint that can remove multiple original files, and only for
    audit rows created by a matching bulk-delete/request call."""
    audits = session.execute(
        select(DeletionAudit).where(DeletionAudit.batch_id == body.batch_id, DeletionAudit.result == "PENDING")
    ).scalars().all()
    if not audits:
        raise HTTPException(400, "No matching pending bulk-delete request; call bulk-delete/request first")

    # Same server-side cooldown as the single-photo flow, applied to the batch:
    # no confirmation can arrive implausibly soon after its own request.
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    oldest_request = min(a.requested_at for a in audits if a.requested_at)
    elapsed = (now - oldest_request).total_seconds()
    if elapsed < MIN_CONFIRM_DELAY_SECONDS:
        raise HTTPException(429, "Please wait a moment before confirming this deletion (safety cooldown).")

    succeeded, failed = [], []
    for audit in audits:
        photo = session.get(Photo, audit.photo_id) if audit.photo_id is not None else None
        if photo is None or photo.is_deleted:
            audit.result = "FAILED"
            audit.error_message = "Photo not found or already deleted"
            audit.confirmed_at = now
            failed.append({"photo_id": audit.photo_id, "error": audit.error_message})
            continue

        try:
            _assert_within_configured_roots(photo, config)
        except HTTPException as exc:
            audit.result = "FAILED"
            audit.error_message = str(exc.detail)
            audit.confirmed_at = now
            failed.append({"photo_id": photo.id, "error": audit.error_message})
            continue

        current_path = Path(photo.path)
        if not current_path.exists():
            audit.result = "FAILED"
            audit.error_message = "File no longer exists at the recorded path"
            audit.confirmed_at = now
            failed.append({"photo_id": photo.id, "error": audit.error_message})
            continue

        if photo.sha256:
            try:
                current_hash = sha256_of_file(str(current_path))
            except Exception as exc:  # noqa: BLE001
                audit.result = "FAILED"
                audit.error_message = f"Could not re-verify file before deletion: {exc}"
                audit.confirmed_at = now
                failed.append({"photo_id": photo.id, "error": audit.error_message})
                continue
            if current_hash != photo.sha256:
                audit.result = "FAILED"
                audit.error_message = "File content has changed since it was last scanned; refusing to delete"
                audit.confirmed_at = now
                failed.append({"photo_id": photo.id, "error": audit.error_message})
                continue

        move_result = safe_file_operations.move_file_to_trash(str(current_path))
        audit.confirmed_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        if not move_result.success:
            audit.result = "FAILED"
            audit.error_message = move_result.error_message
            failed.append({"photo_id": photo.id, "error": move_result.error_message})
            continue

        audit.result = "SUCCESS"
        photo.is_deleted = True
        photo.deleted_at = audit.confirmed_at
        refresh_group_after_removal(session, photo.duplicate_group_id)
        if photo.bw_group_id != photo.duplicate_group_id:
            refresh_group_after_removal(session, photo.bw_group_id)
        succeeded.append(photo.id)

    session.flush()
    logger.info("Bulk delete batch %s: %d succeeded, %d failed", body.batch_id, len(succeeded), len(failed))
    return {"batch_id": body.batch_id, "succeeded": succeeded, "failed": failed}
