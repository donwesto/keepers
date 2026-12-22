"""Editing photo metadata (single and bulk), written into the files -- see
app/file_metadata.py for the fields and where they go.

- GET  /api/metadata/photo/{id}  read a photo's metadata (and cache it for display/search)
- POST /api/metadata/plan        read-only: what an edit of these photos would write where
- POST /api/metadata/apply       the user's confirmed edit: written through
                                 safe_file_operations.write_metadata, logged with the
                                 values before (metadata_audit), library updated
- POST /api/metadata/undo        puts a batch's previous values back

A RAW file and the JPEG of the same shot are edited together.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import file_metadata as fm
from app import safe_file_operations
from app.api.routes_photos import MAX_BULK_PHOTOS
from app.config import AppConfig
from app.db.models import Face, FaceScan, MetadataAudit, Photo, TagDecision
from app.deps import get_config, get_session
from app.scanner import blur_crops, clip_model
from app.scanner.faces import crop_path
from app.scanner import rotation_classifier as rc
from app.scanner.hashing import sha256_of_file
from app.scanner.job_manager import scan_controller
from app.scanner.thumbnails import thumbnail_path_for

router = APIRouter(prefix="/api/metadata", tags=["metadata"])


class Change(BaseModel):
    """Only the fields that are sent are changed. Text: "" clears it."""
    title: str | None = None
    caption: str | None = None
    creator: str | None = None
    copyright: str | None = None
    sublocation: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None
    keywords: list[str] | None = None  # replaces all keywords
    keywords_add: list[str] | None = None
    keywords_remove: list[str] | None = None
    capture_time: str | None = None  # ISO, e.g. 2011-04-01T18:05:09
    capture_shift_minutes: int | None = None
    gps: list[float] | None = None  # [lat, lon]; null clears


class ApplyRequest(BaseModel):
    photo_ids: list[int]
    change: Change


class PlanRequest(BaseModel):
    photo_ids: list[int]


class UndoRequest(BaseModel):
    batch_id: str


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _within_sources(path: str, config: AppConfig) -> bool:
    resolved = Path(path).resolve()
    return any(resolved.is_relative_to(Path(root).resolve()) for root in config.source_directories)


def _exiftool() -> str:
    try:
        return fm.exiftool_path()
    except fm.MetadataUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc


def _remember(photo: Photo, values: dict) -> None:
    """Caches the metadata on the photo row (display, search, capture date)."""
    editable = {k: values.get(k) for k in fm.FIELDS}
    photo.file_metadata = json.dumps(editable)
    words = [values.get(f) or "" for f in fm.TEXT_FIELDS] + list(values.get("keywords") or [])
    photo.metadata_text = " ".join(w for w in words if w) or None
    if values.get("capture_time"):
        photo.capture_date = datetime.datetime.fromisoformat(values["capture_time"])


def _copy_cached(old: Path, new: Path) -> bool:
    if old.exists() and not new.exists():
        shutil.copyfile(old, new)
    return new.exists()


def _content_changed(session: Session, config: AppConfig, photo: Photo) -> None:
    """The file's bytes changed but not its picture: give everything keyed by the old
    content hash (thumbnail, model features, faces, the user's decisions) to the new
    one, and record size/date so the next scan doesn't analyze it again."""
    old_sha, new_sha = photo.sha256, sha256_of_file(photo.path)
    stat = os.stat(photo.path)
    photo.file_size = stat.st_size
    photo.filesystem_modified_date = datetime.datetime.fromtimestamp(stat.st_mtime, tz=datetime.timezone.utc).replace(tzinfo=None)
    if not old_sha or old_sha == new_sha:
        photo.sha256 = new_sha
        return
    if _copy_cached(thumbnail_path_for(config.thumbnails_dir, old_sha), thumbnail_path_for(config.thumbnails_dir, new_sha)):
        photo.thumbnail_path = str(thumbnail_path_for(config.thumbnails_dir, new_sha))
    _copy_cached(rc.feature_path(config.rotation_features_dir, old_sha), rc.feature_path(config.rotation_features_dir, new_sha))
    _copy_cached(blur_crops.features_path(config.blur_crop_features_dir, old_sha),
                 blur_crops.features_path(config.blur_crop_features_dir, new_sha))
    _copy_cached(clip_model.embedding_path(config.content_embeddings_dir, old_sha),
                 clip_model.embedding_path(config.content_embeddings_dir, new_sha))
    # Decisions are about the picture; an exact twin may still use the old hash, so copy.
    for decision in session.execute(
        select(TagDecision).where((TagDecision.sha256 == old_sha) | (TagDecision.other_sha256 == old_sha))
    ).scalars().all():
        session.add(TagDecision(
            kind=decision.kind, decision=decision.decision,
            sha256=new_sha if decision.sha256 == old_sha else decision.sha256,
            other_sha256=new_sha if decision.other_sha256 == old_sha else decision.other_sha256,
            photo_id=decision.photo_id, other_photo_id=decision.other_photo_id, signal=decision.signal,
        ))
    # The faces found in the picture and the names the user gave them (copied too).
    scan = session.get(FaceScan, old_sha)
    if scan is not None and session.get(FaceScan, new_sha) is None:
        session.add(FaceScan(sha256=new_sha, faces=scan.faces, source=scan.source, scanned_at=scan.scanned_at))
        for face in session.execute(select(Face).where(Face.sha256 == old_sha)).scalars().all():
            _copy_cached(crop_path(config.face_crops_dir, old_sha, face.number), crop_path(config.face_crops_dir, new_sha, face.number))
            session.add(Face(**{c.name: getattr(face, c.name) for c in Face.__table__.columns
                                if c.name not in ("id", "sha256", "created_at")}, sha256=new_sha))
    photo.sha256 = new_sha


def _photos_with_partners(session: Session, ids: list[int]) -> list[Photo]:
    if not ids:
        raise HTTPException(400, "No photos selected")
    if len(ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"At most {MAX_BULK_PHOTOS} photos at once")
    photos = {p.id: p for p in (session.get(Photo, i) for i in dict.fromkeys(ids))
              if p is not None and not p.is_deleted and not p.is_missing}
    pair_ids = {p.raw_pair_id for p in photos.values() if p.raw_pair_id}
    if pair_ids:
        for partner in session.execute(select(Photo).where(Photo.raw_pair_id.in_(pair_ids))).scalars():
            if not partner.is_deleted and not partner.is_missing:
                photos.setdefault(partner.id, partner)
    return list(photos.values())


def _targets(photos: list[Photo], config: AppConfig):
    """[(photo, target path, kind)] and [(name, reason)] for the ones left out."""
    usable, skipped = [], []
    for photo in photos:
        target = fm.target_for(photo.path)
        if target is None:
            skipped.append((photo.filename, f"{photo.extension} files can't hold metadata"))
        elif not _within_sources(photo.path, config):
            skipped.append((photo.filename, "Not inside a source folder (read-only)"))
        else:
            usable.append((photo, *target))
    return usable, skipped


@router.get("/photo/{photo_id}")
def photo_metadata(photo_id: int, session: Session = Depends(get_session)):
    photo = session.get(Photo, photo_id)
    if photo is None or photo.is_deleted:
        raise HTTPException(404, "Photo not found")
    _exiftool()
    if not os.path.exists(photo.path):
        raise HTTPException(404, "The file wasn't found -- is the drive connected?")
    values = fm.read_photo(photo.path)
    _remember(photo, values)
    session.flush()
    target = fm.target_for(photo.path)
    return {**values, "target": target[1] if target else None,
            "target_name": os.path.basename(target[0]) if target else None}


@router.post("/plan")
def plan_metadata(body: PlanRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Read-only: which files an edit of these photos writes into."""
    photos = _photos_with_partners(session, body.photo_ids)
    usable, skipped = _targets(photos, config)
    sidecars = [t for _p, t, kind in usable if kind == "sidecar"]
    return {
        "photos": len(photos),
        "embedded": sum(1 for *_x, kind in usable if kind == "embedded"),
        "sidecars": len(sidecars),
        "new_sidecars": sum(1 for t in sidecars if not os.path.exists(t)),
        "partners_added": len(photos) - len(set(body.photo_ids) & {p.id for p in photos}),
        "skipped": [{"name": n, "reason": r} for n, r in skipped],
    }


def _write(session: Session, config: AppConfig, items: list[tuple], batch_id: str,
           changes: dict[int, dict], audit_rows: dict[int, MetadataAudit] | None = None) -> tuple[int, list, list]:
    """items: (photo, target, kind). changes: photo.id -> change. Writes, logs, updates
    the library. With audit_rows (an undo), those rows get the outcome instead."""
    exiftool = _exiftool()
    before = {}
    raws = fm.read([p.path for p, *_x in items] + [t for _p, t, kind in items if kind == "sidecar"])
    for photo, target, kind in items:
        merged = dict(raws.get(photo.path, {}))
        if kind == "sidecar":
            merged.update({k: v for k, v in raws.get(target, {}).items() if k != "SourceFile"})
        before[photo.id] = fm.normalize(merged)
    jobs, job_items, skipped = [], [], []
    for photo, target, kind in items:
        args = fm.args_for(changes[photo.id], before[photo.id], kind)
        if not args:
            skipped.append({"name": photo.filename, "reason": "Nothing to change (e.g. no capture time to shift)"})
            continue
        jobs.append((target, args))
        job_items.append((photo, target, kind))
    results = safe_file_operations.write_metadata(jobs, exiftool)
    written, failed = 0, []
    after = fm.read([p.path for p, *_x in job_items] + [t for _p, t, kind in job_items if kind == "sidecar"])
    for (photo, target, kind), result in zip(job_items, results):
        if audit_rows is not None:
            row = audit_rows[photo.id]
            row.status = "UNDONE" if result.success else "UNDO_FAILED"
            row.undone_at = _now() if result.success else None
            row.error_message = result.error_message
        else:
            session.add(MetadataAudit(
                batch_id=batch_id, photo_id=photo.id, target_path=target, change=json.dumps(changes[photo.id]),
                before=json.dumps({k: before[photo.id].get(k) for k in fm.FIELDS}), sidecar_created=result.created,
                status="WRITTEN" if result.success else "FAILED", error_message=result.error_message,
            ))
        if not result.success:
            failed.append({"name": os.path.basename(target), "error": result.error_message})
            continue
        written += 1
        merged = dict(after.get(photo.path, {}))
        if kind == "sidecar":
            merged.update({k: v for k, v in after.get(target, {}).items() if k != "SourceFile"})
        _remember(photo, fm.normalize(merged))
        if kind == "embedded" and result.changed:
            _content_changed(session, config, photo)
        session.flush()
    return written, failed, skipped


@router.post("/apply")
def apply_metadata(body: ApplyRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; edit metadata when it's done.")
    change = body.change.model_dump(exclude_unset=True)
    if not change:
        raise HTTPException(400, "Nothing to change")
    if change.get("capture_time"):
        try:
            datetime.datetime.fromisoformat(change["capture_time"])
        except ValueError as exc:
            raise HTTPException(400, "Capture time must look like 2011-04-01T18:05:09") from exc
    if "gps" in change and change["gps"] is not None and (
        len(change["gps"]) != 2 or not -90 <= change["gps"][0] <= 90 or not -180 <= change["gps"][1] <= 180
    ):
        raise HTTPException(400, "GPS must be [latitude, longitude]")
    usable, skipped = _targets(_photos_with_partners(session, body.photo_ids), config)
    batch_id = str(uuid.uuid4())
    written, failed, nothing = _write(session, config, usable, batch_id, {p.id: change for p, *_x in usable})
    return {"batch_id": batch_id, "written": written, "failed": failed,
            "skipped": [{"name": n, "reason": r} for n, r in skipped] + nothing}


@router.post("/undo")
def undo_metadata(body: UndoRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; undo when it's done.")
    rows = session.execute(
        select(MetadataAudit).where(MetadataAudit.batch_id == body.batch_id, MetadataAudit.status == "WRITTEN")
    ).scalars().all()
    if not rows:
        raise HTTPException(404, "Nothing to undo in this batch")
    items, changes, by_photo = [], {}, {}
    for row in rows:
        photo = session.get(Photo, row.photo_id) if row.photo_id else None
        target = fm.target_for(photo.path) if photo else None
        if photo is None or target is None or target[0] != row.target_path:
            row.status, row.error_message = "UNDO_FAILED", "The photo was moved or removed since"
            continue
        items.append((photo, *target))
        changes[photo.id] = fm.restore_change(json.loads(row.before), json.loads(row.change))
        by_photo[photo.id] = row
    undone, failed, _ = _write(session, config, items, body.batch_id, changes, audit_rows=by_photo)
    return {"undone": undone, "failed": failed}
