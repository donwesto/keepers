"""What the user decides about a photo: quality labels, review marks, ratings, blur
verdicts and dismissed tags, one photo or a selection. Metadata only."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.photos.common import (
    MANUAL_ASSIGNABLE_LABELS,
    MAX_BULK_PHOTOS,
    BulkIdsRequest,
    _detail,
    _get_present_photo,
    _summary,
)
from app.db.crud import reset_manual_label, set_manual_label
from app.db.models import Photo
from app.deps import get_session
from app import tag_decisions

router = APIRouter(prefix="/api/photos", tags=["photos"])


class BulkQualityUpdateRequest(BaseModel):
    photo_ids: list[int]
    quality_label: str
    notes: str | None = None


@router.patch("/bulk-quality")
def bulk_update_quality(body: BulkQualityUpdateRequest, session: Session = Depends(get_session)):
    """Multi-select bulk labeling only -- e.g. select a duplicate group and mark
    the extras POOR in one action. Deletion always stays single-photo and
    individually confirmed; this endpoint never touches source files."""
    label = body.quality_label.upper()
    if label not in MANUAL_ASSIGNABLE_LABELS:
        raise HTTPException(400, f"quality_label must be one of {sorted(MANUAL_ASSIGNABLE_LABELS)}")
    if not body.photo_ids:
        raise HTTPException(400, "photo_ids must not be empty")
    if len(body.photo_ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"Cannot bulk-update more than {MAX_BULK_PHOTOS} photos at once")

    updated, skipped = [], []
    for photo_id in body.photo_ids:
        photo = session.get(Photo, photo_id)
        if photo is None or photo.is_deleted:
            skipped.append(photo_id)
            continue
        set_manual_label(session, photo, label, body.notes)
        updated.append(photo_id)
    session.flush()
    return {"updated": updated, "skipped": skipped}


@router.post("/bulk-quality/reset")
def bulk_reset_quality(body: BulkIdsRequest, session: Session = Depends(get_session)):
    if not body.photo_ids:
        raise HTTPException(400, "photo_ids must not be empty")
    if len(body.photo_ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"Cannot bulk-update more than {MAX_BULK_PHOTOS} photos at once")

    updated, skipped = [], []
    for photo_id in body.photo_ids:
        photo = session.get(Photo, photo_id)
        if photo is None or photo.is_deleted:
            skipped.append(photo_id)
            continue
        reset_manual_label(session, photo)
        updated.append(photo_id)
    session.flush()
    return {"updated": updated, "skipped": skipped}


class QualityUpdateRequest(BaseModel):
    quality_label: str
    notes: str | None = None


@router.patch("/{photo_id}/quality")
def update_quality(photo_id: int, body: QualityUpdateRequest, session: Session = Depends(get_session)):
    label = body.quality_label.upper()
    if label not in MANUAL_ASSIGNABLE_LABELS:
        raise HTTPException(400, f"quality_label must be one of {sorted(MANUAL_ASSIGNABLE_LABELS)}")
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    set_manual_label(session, photo, label, body.notes)
    session.flush()
    return _detail(photo)


@router.post("/{photo_id}/quality/reset")
def reset_quality(photo_id: int, session: Session = Depends(get_session)):
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    reset_manual_label(session, photo)
    session.flush()
    return _detail(photo)


class MarkRequest(BaseModel):
    # Required-but-nullable on purpose: clearing a mark means sending an explicit
    # {"mark": null}, so a malformed request can't silently wipe someone's marks.
    mark: Literal["DELETE", "KEEP"] | None


@router.patch("/{photo_id}/mark")
def set_review_mark(photo_id: int, body: MarkRequest, session: Session = Depends(get_session)):
    """Flags a photo "to delete" or "to keep" while reviewing. Metadata only: a
    DELETE mark never touches the file or enters any deletion queue -- removing
    files still requires the explicit review-and-confirm delete flows."""
    photo = _get_present_photo(session, photo_id)
    photo.review_mark = body.mark
    session.flush()
    return _summary(photo)


@router.post("/bulk-unmark-delete")
def bulk_unmark_delete(body: BulkIdsRequest, session: Session = Depends(get_session)):
    """Takes the "to delete" mark off every selected photo in one go. Only DELETE marks
    are cleared: unmarked photos and KEEP marks are left exactly as they are. Metadata
    only, like the single-photo mark."""
    if len(body.photo_ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"At most {MAX_BULK_PHOTOS} photos per request")
    changed = 0
    for photo_id in dict.fromkeys(body.photo_ids):
        photo = session.get(Photo, photo_id)
        if photo is None or photo.is_deleted or photo.is_missing:
            continue
        if photo.review_mark == "DELETE":
            photo.review_mark = None
            changed += 1
    session.flush()
    return {"changed": changed}


class RatingRequest(BaseModel):
    rating: Annotated[int, Field(ge=1, le=5)] | None  # 5 = best; null clears


@router.patch("/{photo_id}/rating")
def set_rating(photo_id: int, body: RatingRequest, session: Session = Depends(get_session)):
    photo = _get_present_photo(session, photo_id)
    photo.rating = body.rating
    session.flush()
    return _summary(photo)


# --- Removing automatic tags (duplicate / rotation) ------------------------------
# Only database fields change. The decision is remembered (tag_decisions), so the
# next duplicate detection or scan doesn't put the tag back.

class DismissTagRequest(BaseModel):
    kind: Literal["duplicate", "bw_duplicate", "rotation"]


class BlurVerdictRequest(BaseModel):
    # Required-but-nullable, like marks: taking a verdict back is an explicit null.
    verdict: Literal["SHARP", "SOFT", "BAD", "BLURRY"] | None


class BulkBlurVerdictRequest(BlurVerdictRequest):
    photo_ids: list[int]


@router.patch("/{photo_id}/blur-verdict")
def set_blur_verdict(photo_id: int, body: BlurVerdictRequest, session: Session = Depends(get_session)):
    """The user's own judgement of focus (sharp / soft but keep / bad blur), used to
    train and measure the blur check. Metadata only."""
    photo = _get_present_photo(session, photo_id)
    tag_decisions.set_blur_verdict(session, photo, body.verdict)
    session.flush()
    return _summary(photo)


@router.post("/bulk-blur-verdict")
def bulk_set_blur_verdict(body: BulkBlurVerdictRequest, session: Session = Depends(get_session)):
    if len(body.photo_ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"At most {MAX_BULK_PHOTOS} photos per request")
    changed = 0
    for photo_id in body.photo_ids:
        photo = session.get(Photo, photo_id)
        if photo is None or photo.is_deleted or photo.is_missing:
            continue
        if photo.blur_verdict != body.verdict:
            tag_decisions.set_blur_verdict(session, photo, body.verdict)
            changed += 1
    session.flush()
    return {"changed": changed}


class BulkDismissTagRequest(DismissTagRequest):
    photo_ids: list[int]


@router.post("/{photo_id}/dismiss-tag")
def dismiss_tag(photo_id: int, body: DismissTagRequest, session: Session = Depends(get_session)):
    photo = session.get(Photo, photo_id)
    if photo is None or photo.is_deleted:
        raise HTTPException(404, "Photo not found")
    changed = tag_decisions.dismiss(session, photo, body.kind)
    session.flush()
    # Every photo whose tag changed -- for a duplicate that includes its group-mates.
    return {"photos": [_summary(p) for p in changed]}


@router.post("/bulk-dismiss-tag")
def bulk_dismiss_tag(body: BulkDismissTagRequest, session: Session = Depends(get_session)):
    if len(body.photo_ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"At most {MAX_BULK_PHOTOS} photos per request")
    changed: set[int] = set()
    for photo_id in body.photo_ids:
        photo = session.get(Photo, photo_id)
        if photo is None or photo.is_deleted:
            continue
        changed.update(p.id for p in tag_decisions.dismiss(session, photo, body.kind))
        session.flush()  # the next photo may be a group-mate whose tag just changed
    return {"changed": len(changed)}
