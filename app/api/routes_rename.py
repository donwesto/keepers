"""Renaming photos (single and bulk): preview, confirm, undo.

1. POST /plan     -- read-only: old -> new name for every file, and what needs a closer look.
2. POST /execute  -- the user's confirmation: renames exactly the files the preview showed
                     (anything that changed since is skipped), through
                     safe_file_operations.rename_file, logs every file in rename_audit,
                     and updates the photos' path/filename -- no rescan needed.
3. POST /undo     -- renames a batch back, as long as the old names are still free.
"""

from __future__ import annotations

import datetime
import os
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import safe_file_operations
from app.api.routes_photos import MAX_BULK_PHOTOS
from app.config import AppConfig
from app.db.models import Photo, RenameAudit
from app.deps import get_config, get_session
from app.renaming import PRESETS, PlannedRename, RenameSource, TemplateError, plan
from app.scanner.job_manager import scan_controller

router = APIRouter(prefix="/api/rename", tags=["rename"])


class PlanRequest(BaseModel):
    photo_ids: list[int]
    template: str
    start: int = 1


class ExecuteRequest(PlanRequest):
    # old path -> new path, exactly as the user saw it in the preview
    expected: dict[str, str]


class UndoRequest(BaseModel):
    batch_id: str


def _within_sources(path: str, config: AppConfig) -> bool:
    resolved = Path(path).resolve()
    return any(resolved.is_relative_to(Path(root).resolve()) for root in config.source_directories)


def _source(photo: Photo) -> RenameSource:
    taken = photo.capture_date or photo.filesystem_modified_date
    return RenameSource(photo.id, photo.path, taken, photo.raw_pair_id)


def _plan(session: Session, config: AppConfig, body: PlanRequest) -> list[PlannedRename]:
    if not body.photo_ids:
        raise HTTPException(400, "No photos selected")
    if len(body.photo_ids) > MAX_BULK_PHOTOS:
        raise HTTPException(400, f"At most {MAX_BULK_PHOTOS} photos per rename")
    photos = [p for p in (session.get(Photo, pid) for pid in dict.fromkeys(body.photo_ids))
              if p is not None and not p.is_deleted and not p.is_missing]
    pair_ids = {p.raw_pair_id for p in photos if p.raw_pair_id}
    partners: dict[str, list[RenameSource]] = {}
    if pair_ids:
        for p in session.execute(select(Photo).where(Photo.raw_pair_id.in_(pair_ids), Photo.is_deleted.is_(False))).scalars():
            if not p.is_missing:
                partners.setdefault(p.raw_pair_id, []).append(_source(p))
    try:
        planned = plan([_source(p) for p in photos], partners, body.template, body.start)
    except TemplateError as exc:
        raise HTTPException(400, str(exc)) from exc
    for item in planned:
        if item.status == "rename" and not _within_sources(item.old_path, config):
            item.status, item.reason = "check", "Not inside a source folder (read-only)"
    return planned


def _item(p: PlannedRename) -> dict:
    return {"photo_id": p.photo_id, "old_path": p.old_path, "new_path": p.new_path,
            "old_name": os.path.basename(p.old_path), "new_name": os.path.basename(p.new_path),
            "status": p.status, "reason": p.reason, "sidecar": p.sidecar, "shot": p.shot}


@router.get("/presets")
def presets():
    return {"presets": PRESETS}


@router.post("/plan")
def plan_rename(body: PlanRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Read-only preview. Never touches a file."""
    planned = _plan(session, config, body)
    counts = {status: sum(1 for p in planned if p.status == status) for status in ("rename", "check", "unchanged")}
    return {"items": [_item(p) for p in planned], "counts": counts}


@router.post("/execute")
def execute_rename(body: ExecuteRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; rename when it's done.")
    planned = [p for p in _plan(session, config, body) if p.status == "rename"]
    batch_id = str(uuid.uuid4())
    renamed, skipped, failed = 0, [], []
    for p in planned:
        if body.expected.get(p.old_path) != p.new_path:
            skipped.append(os.path.basename(p.old_path))  # not what the user confirmed
            continue
        result = safe_file_operations.rename_file(p.old_path, p.new_path)
        session.add(RenameAudit(batch_id=batch_id, photo_id=p.photo_id, old_path=p.old_path, new_path=p.new_path,
                                template=body.template, status="RENAMED" if result.success else "FAILED",
                                error_message=result.error_message))
        if not result.success:
            failed.append({"name": os.path.basename(p.old_path), "error": result.error_message})
            continue
        renamed += 1
        if p.photo_id is not None:
            photo = session.get(Photo, p.photo_id)
            photo.path, photo.filename = p.new_path, os.path.basename(p.new_path)
        session.flush()
    return {"batch_id": batch_id, "renamed": renamed, "skipped": skipped, "failed": failed}


@router.get("/batches")
def recent_batches(limit: int = 5, session: Session = Depends(get_session)):
    rows = session.execute(select(RenameAudit).order_by(RenameAudit.id.desc()).limit(2000)).scalars().all()
    batches: dict[str, dict] = {}
    for row in rows:
        b = batches.setdefault(row.batch_id, {"batch_id": row.batch_id, "renamed_at": row.renamed_at.isoformat(),
                                              "template": row.template, "files": 0, "undoable": 0})
        b["files"] += 1
        b["undoable"] += row.status == "RENAMED"
    return {"batches": list(batches.values())[:limit]}


@router.post("/undo")
def undo_rename(body: UndoRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; undo when it's done.")
    rows = session.execute(
        select(RenameAudit).where(RenameAudit.batch_id == body.batch_id, RenameAudit.status == "RENAMED")
        .order_by(RenameAudit.id.desc())
    ).scalars().all()
    if not rows:
        raise HTTPException(404, "Nothing to undo in this batch")
    undone, failed = 0, []
    for row in rows:
        if not _within_sources(row.new_path, config):
            failed.append({"name": os.path.basename(row.new_path), "error": "No longer inside a source folder"})
            continue
        result = safe_file_operations.rename_file(row.new_path, row.old_path)
        if not result.success:
            row.status, row.error_message = "UNDO_FAILED", result.error_message
            failed.append({"name": os.path.basename(row.new_path), "error": result.error_message})
            continue
        row.status, row.undone_at = "UNDONE", datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        undone += 1
        if row.photo_id is not None:
            photo = session.get(Photo, row.photo_id)
            if photo is not None and photo.path == row.new_path:
                photo.path, photo.filename = row.old_path, os.path.basename(row.old_path)
        session.flush()
    return {"undone": undone, "failed": failed}
