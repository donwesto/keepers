"""Rotating photos, one or a selection."""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import safe_file_operations
from app.api.photos.common import MAX_BULK_ROTATE, _assert_within_configured_roots, _detail
from app.config import AppConfig
from app.db.models import Photo, RotationAudit
from app.deps import get_config, get_session
from app import tag_decisions
from app.scanner.pipeline import reprocess_photo_by_path

router = APIRouter(prefix="/api/photos", tags=["photos"])


# --- Rotation -----------------------------------------------------------------
# Automatic detection only ever produces a
# suggestion on Photo.suggested_rotation. The only way pixels/EXIF actually
# change is one of the two endpoints below, which always go through
# app/safe_file_operations.py.

ROTATE_DIRECTIONS = {"LEFT", "RIGHT"}


def _rotate_one_photo(session: Session, config: AppConfig, photo: Photo, direction: str, batch_id: str | None) -> dict:
    """Shared by single and bulk rotate. Returns a small per-photo result dict;
    never raises for an individual photo's failure (mirrors the scanner's
    "one bad file must not abort the batch" philosophy)."""
    audit = RotationAudit(photo_id=photo.id, original_path=photo.path, direction=direction, batch_id=batch_id)
    session.add(audit)

    try:
        _assert_within_configured_roots(photo, config)
    except HTTPException as exc:
        audit.result = "FAILED"
        audit.error_message = str(exc.detail)
        audit.applied_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        return {"photo_id": photo.id, "success": False, "error": audit.error_message}

    result = safe_file_operations.rotate_image_file(photo.path, photo.extension, direction)
    audit.applied_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    audit.result = result.result
    audit.error_message = result.error_message
    audit.old_sha256 = result.old_sha256
    audit.new_sha256 = result.new_sha256

    if not result.success:
        return {"photo_id": photo.id, "success": False, "error": result.error_message}

    reprocess_photo_by_path(session, config, photo.path)
    session.flush()
    return {"photo_id": photo.id, "success": True, "error": None}


class RotateRequest(BaseModel):
    direction: str
    # True when the user applied the rotation tag's suggestion: recorded as "accepted"
    # so detection can later be measured against what the user actually did.
    from_suggestion: bool = False


@router.post("/{photo_id}/rotate")
def rotate_photo(photo_id: int, body: RotateRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    direction = body.direction.upper()
    if direction not in ROTATE_DIRECTIONS:
        raise HTTPException(400, f"direction must be one of {sorted(ROTATE_DIRECTIONS)}")
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    if photo.is_deleted:
        raise HTTPException(409, "Photo has been deleted")
    if body.from_suggestion:
        tag_decisions.accept_rotation(session, photo)  # before rotating: the content hash changes

    outcome = _rotate_one_photo(session, config, photo, direction, batch_id=None)
    session.flush()
    if not outcome["success"]:
        raise HTTPException(422, outcome["error"] or "Rotation failed")

    photo = session.get(Photo, photo_id)  # reprocess_photo_by_path may have replaced the row's fields
    return _detail(photo)


class BulkRotateRequest(BaseModel):
    photo_ids: list[int]
    direction: str


@router.post("/bulk-rotate")
def bulk_rotate(body: BulkRotateRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    direction = body.direction.upper()
    if direction not in ROTATE_DIRECTIONS:
        raise HTTPException(400, f"direction must be one of {sorted(ROTATE_DIRECTIONS)}")
    if not body.photo_ids:
        raise HTTPException(400, "photo_ids must not be empty")
    if len(body.photo_ids) > MAX_BULK_ROTATE:
        raise HTTPException(400, f"Cannot bulk-rotate more than {MAX_BULK_ROTATE} photos at once")

    batch_id = str(uuid.uuid4())
    results = []
    for photo_id in body.photo_ids:
        photo = session.get(Photo, photo_id)
        if photo is None or photo.is_deleted:
            results.append({"photo_id": photo_id, "success": False, "error": "Photo not found or already deleted"})
            continue
        results.append(_rotate_one_photo(session, config, photo, direction, batch_id))
        session.flush()

    return {
        "batch_id": batch_id,
        "succeeded": [r["photo_id"] for r in results if r["success"]],
        "failed": [r for r in results if not r["success"]],
    }
