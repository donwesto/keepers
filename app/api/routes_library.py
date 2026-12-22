from __future__ import annotations

import logging
import threading
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import AppConfig
from app.db.session import audit_tables_ready, get_engine
from app.deps import get_config, get_session
from app import library_sync
from app.scanner.job_manager import scan_controller
from app.volumes import connected_sources

logger = logging.getLogger("keepers.app")

router = APIRouter(prefix="/api/library", tags=["library"])

# The last check's candidates, so "confirm" removes exactly what the user was shown
# and nothing a later change to the disk might add. One pending sync at a time.
_pending: dict[str, list[int]] = {}
_lock = threading.Lock()


def _refuse_during_scan() -> None:
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; sync the library after it finishes.")


@router.post("/sync/check")
def sync_check(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Report the photos whose file was moved or is gone from disk. Changes nothing."""
    _refuse_during_scan()
    report = library_sync.check(session, connected_sources(config.source_directories))
    sync_id = uuid.uuid4().hex
    with _lock:
        _pending.clear()
        _pending[sync_id] = (list(report.candidates), dict(report.moved))
    return {
        "sync_id": sync_id,
        "checked": report.checked,
        "removable": len(report.candidates),
        "moved": len(report.moved),
        "moved_folders": [{"folder": f, "count": n} for f, n in report.moved_folders.most_common(8)],
        "by_reason": {
            reason: report.by_reason.get(reason, 0)
            for reason in (library_sync.DELETED_IN_APP, library_sync.MISSING, library_sync.GONE)
        },
        "top_folders": [{"folder": f, "count": n} for f, n in report.by_folder.most_common(8)],
        "other_folders": max(0, len(report.by_folder) - 8),
        "unavailable_volumes": [{"volume": v, "count": n} for v, n in report.unavailable_volumes.most_common()],
        "restored": report.restored,
    }


class SyncConfirmRequest(BaseModel):
    sync_id: str


@router.post("/sync/confirm")
def sync_confirm(
    body: SyncConfirmRequest,
    session: Session = Depends(get_session),
    config: AppConfig = Depends(get_config),
):
    _refuse_during_scan()
    if not audit_tables_ready(get_engine()):
        raise HTTPException(
            500, "The database upgrade needed for syncing didn't complete (see the app log); nothing was removed."
        )
    with _lock:
        pending = _pending.pop(body.sync_id, None)
    if pending is None:
        raise HTTPException(400, "This check is out of date; run the library check again.")
    photo_ids, moved = pending
    relinked = library_sync.apply_moves(session, moved)
    result = library_sync.purge(session, photo_ids)
    result["moved"] = relinked
    session.commit()  # rows are gone for good before their cached images are
    freed = library_sync.remove_cached_images(result.pop("unused_hashes"), config.thumbnails_dir, config.previews_dir)
    logger.info("Library sync: %s photos followed to their new place, removed %s photo rows (%s skipped, %s cache bytes freed)",
                relinked, result["removed"], result["skipped"], freed)
    return {**result, "cache_bytes_freed": freed}
