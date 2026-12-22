"""The viewer's Export (app/photo_export.py): pick a place in the Finder, then copies of
the photos go into a new folder there."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app import photo_export
from app.api.photos.common import BulkIdsRequest
from app.config import AppConfig
from app.db.models import Photo
from app.db.session import session_scope
from app.deps import get_config
from app.finder import choose_folder

router = APIRouter(prefix="/api/photos/export", tags=["photos"])


@router.post("")
def export_photos(body: BulkIdsRequest, config: AppConfig = Depends(get_config)):
    """Opens the Finder dialog, waits for the answer and starts copying. The place can only
    come from that dialog. Exactly the given photos are copied (not the other half of a
    RAW + JPEG pair, nor .xmp files), without the ones marked for deletion."""
    if photo_export.is_running():
        raise HTTPException(409, "Another export is still running")
    wanted = set(body.photo_ids)
    with session_scope() as session:  # closed again before the dialog, which can stay open for long
        rows = session.execute(
            select(Photo.id, Photo.path, Photo.filename, Photo.file_size)
            .where(Photo.is_deleted.is_(False), Photo.review_mark.is_distinct_from("DELETE")).order_by(Photo.id)
        ).all()
    rows = [r for r in rows if r.id in wanted]
    if not rows:
        raise HTTPException(400, "There is nothing to export: these photos are marked for deletion or gone.")
    size = sum(r.file_size or 0 for r in rows)
    try:
        chosen = choose_folder(
            f"Choose where to put the new folder with copies ({len(rows):,} {'file' if len(rows) == 1 else 'files'}, "
            f"{size / 1e6:,.0f} MB)", str(Path.home()))
    except Exception as exc:  # noqa: BLE001 - reported to the user
        raise HTTPException(500, f"Couldn't open the Finder dialog: {exc}") from exc
    if chosen is None:
        return {"state": "CANCELLED"}
    problem = photo_export.problem_with(chosen, config.source_directories, config.app_support_dir, size)
    if problem:
        raise HTTPException(400, problem)
    try:
        photo_export.start([(r.path, r.filename) for r in rows], chosen)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return photo_export.status()


@router.get("/status")
def export_status():
    return photo_export.status()


@router.post("/cancel")
def cancel_export():
    photo_export.cancel()
    return photo_export.status()
