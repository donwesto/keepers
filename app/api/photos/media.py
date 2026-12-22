"""One photo and its files: details, Show in Finder, thumbnail, preview, video, full size
and focus point."""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session

from app.api.photos.common import _cache_headers, _detail, logger
from app.config import AppConfig
from app.db.models import Photo
from app.deps import get_config, get_session
from app import face_labels
from app.finder import reveal_in_finder
from app.scanner.face_detection import face_boxes
from app.scanner.image_io import open_image_readonly
from app.scanner.quality_technical import strongest_detail_center
from app.scanner.thumbnails import preview_image, preview_jpeg, thumbnail_path_for

router = APIRouter(prefix="/api/photos", tags=["photos"])


@router.get("/{photo_id}")
def get_photo(photo_id: int, session: Session = Depends(get_session)):
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    # The faces found in it and who they are (face search); [] until it has looked.
    return {**_detail(photo), "faces": face_labels.faces_of_photo(session, photo.sha256)}


@router.post("/{photo_id}/reveal")
def reveal_photo(photo_id: int, session: Session = Depends(get_session)):
    """Open a Finder window with this photo's original file selected."""
    photo = session.get(Photo, photo_id)
    if photo is None or photo.is_deleted:
        raise HTTPException(404, "Photo not found")
    if not Path(photo.path).exists():
        raise HTTPException(404, "The original file wasn't found -- is the drive connected?")
    try:
        reveal_in_finder(photo.path)
    except Exception as exc:  # noqa: BLE001 - reported to the user, never fatal
        logger.warning("Show in Finder failed for %s: %s", photo.path, exc)
        raise HTTPException(500, f"Couldn't show the file in the Finder: {exc}") from exc
    return {"path": photo.path}


@router.get("/{photo_id}/thumbnail")
def get_thumbnail(
    photo_id: int,
    v: str | None = Query(None),
    session: Session = Depends(get_session),
    config: AppConfig = Depends(get_config),
):
    photo = session.get(Photo, photo_id)
    if photo is None or not photo.thumbnail_path:
        raise HTTPException(404, "Thumbnail not available")
    # The thumbnail is named by the content hash inside the CURRENT data folder. The
    # absolute path stored in the row can point at another data folder (a copy the
    # database was used from, a moved or temporary one), so it is only a fallback.
    candidates = [thumbnail_path_for(config.thumbnails_dir, photo.sha256)] if photo.sha256 else []
    candidates.append(Path(photo.thumbnail_path))
    path = next((p for p in candidates if p.is_file() and p.stat().st_size > 0), None)
    if path is None:
        raise HTTPException(404, "Thumbnail file missing from cache")
    return FileResponse(path, media_type="image/jpeg", headers=_cache_headers(photo, v))


@router.get("/{photo_id}/preview")
def get_preview(
    photo_id: int,
    v: str | None = Query(None),
    session: Session = Depends(get_session),
    config: AppConfig = Depends(get_config),
):
    """Large view of a photo (what opens when you click a thumbnail).

    Rendered from the original when asked for, and not stored: the latest few stay in
    memory (and the browser keeps the ones it has seen), so paging back and forth
    doesn't re-read big originals from a slow drive. Formats browsers can't show
    (TIFF, HEIC, RAW) still work. The original file is only ever read, never modified.
    """
    photo = session.get(Photo, photo_id)
    if photo is None or photo.is_deleted or photo.is_missing:
        raise HTTPException(404, "Photo not available")
    if photo.scan_status != "ANALYZED" or not photo.sha256:
        raise HTTPException(404, "No preview: this file could not be read by the last scan")
    try:
        data = preview_jpeg(photo.path, photo.sha256, config.preview_max_edge)
    except FileNotFoundError:
        raise HTTPException(404, "The original file wasn't found -- is the drive connected?") from None
    except Exception as exc:  # noqa: BLE001 - any decode/IO failure is reported, never fatal
        logger.warning("Preview failed for photo %s (%s): %s", photo_id, photo.path, exc)
        raise HTTPException(422, f"Could not read this image: {exc}") from exc
    return Response(data, media_type="image/jpeg", headers=_cache_headers(photo, v))


@router.get("/{photo_id}/video")
def get_video(photo_id: int, session: Session = Depends(get_session)):
    """The video file itself, for playing it in the large view. Sent as it is, in parts as
    the player asks for them (so it can jump around). The file is only read."""
    photo = session.get(Photo, photo_id)
    if photo is None or photo.is_deleted or photo.is_missing or photo.scan_status != "VIDEO":
        raise HTTPException(404, "Video not available")
    if not Path(photo.path).is_file():
        raise HTTPException(404, "The original file wasn't found -- is the drive connected?")
    # Sent as mp4 also for a .mov: same container family, and Chrome plays an iPhone
    # .mov labelled mp4 but may refuse it labelled video/quicktime.
    return FileResponse(photo.path, media_type="video/mp4")


# Formats a browser shows as they are; anything else is converted for viewing.
_BROWSER_FORMATS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _viewable(session: Session, photo_id: int) -> Photo:
    photo = session.get(Photo, photo_id)
    if photo is None or photo.is_deleted or photo.is_missing or photo.scan_status != "ANALYZED" or not photo.sha256:
        raise HTTPException(404, "Photo not available")
    if not Path(photo.path).exists():
        raise HTTPException(404, "The original file wasn't found -- is the drive connected?")
    return photo


@router.get("/{photo_id}/full")
def get_full_size(photo_id: int, v: str | None = Query(None), session: Session = Depends(get_session)):
    """The photo at full resolution, for judging focus and noise pixel by pixel.

    JPEG/PNG/WebP originals are sent as they are (the browser turns them upright by
    their EXIF orientation); RAW, HEIC, TIFF... are decoded and sent as a full-size
    JPEG. The original is only ever read.
    """
    photo = _viewable(session, photo_id)
    media_type = _BROWSER_FORMATS.get(Path(photo.path).suffix.lower())
    if media_type:
        return FileResponse(photo.path, media_type=media_type, headers=_cache_headers(photo, v))
    try:
        image = open_image_readonly(photo.path).convert("RGB")
    except Exception as exc:  # noqa: BLE001 - shown in the viewer, never fatal
        raise HTTPException(422, f"Could not read this image: {exc}") from exc
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=95)
    return Response(buffer.getvalue(), media_type="image/jpeg", headers=_cache_headers(photo, v))


@router.get("/{photo_id}/focus-point")
def get_focus_point(photo_id: int, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Where focus is best judged, as fractions of the upright photo: its most detailed
    area (what the blur check looks at) and its largest face, if any."""
    photo = _viewable(session, photo_id)
    try:
        gray = np.array(preview_image(photo.path, config.preview_max_edge).convert("L"))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, f"Could not read this image: {exc}") from exc
    h, w = gray.shape
    y, x = strongest_detail_center(gray)
    faces = face_boxes(gray)
    face = None
    if faces:
        fx, fy, fw, fh = faces[0]
        face = {"x": round((fx + fw / 2) / w, 4), "y": round((fy + fh / 2) / h, 4)}
    return {"detail": {"x": round(x / w, 4), "y": round(y / h, 4)}, "face": face}
