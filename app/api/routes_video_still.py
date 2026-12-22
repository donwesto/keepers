"""Ghost Town (app/video_still.py): a frame of a MOV/MP4 with what passes through it
replaced by background from other frames. Opened from a video's right-click menu. Saving
puts the PNG next to the video, as a new file (app/safe_file_operations.py)."""

from __future__ import annotations

import base64
import logging
import re
from pathlib import Path

import cv2
import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import first_run, model_switches, people_model, safe_file_operations, video_still
from app.api.photos.common import _thumbnail_url
from app.api.routes_pages import templates
from app.config import AppConfig
from app.db.crud import photo_in_library
from app.db.models import Photo
from app.deps import get_config, get_session
from app.scanner.discovery import DiscoveredFile
from app.scanner.job_manager import scan_controller
from app.scanner.pipeline import process_file
from app.video import VideoError
from app.volumes import connected_sources

router = APIRouter(tags=["video-still"])
logger = logging.getLogger("keepers.app")

SHORT_CLIP_SECONDS = 15  # the Ghost Town page offers only clips shorter than this


@router.get("/ghost-town")
def ghost_town_page(request: Request, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """The library's short clips, to pick one for the editor. A clip of unknown length is
    left out; longer ones open from their right-click menu in the library."""
    videos = session.execute(
        select(Photo)
        .where(photo_in_library(connected_sources(config.source_directories)), Photo.scan_status == "VIDEO",
               Photo.video_duration < SHORT_CLIP_SECONDS)
        .order_by(Photo.capture_date.desc().nulls_last(), Photo.filename, Photo.id)
    ).scalars()
    clips = [{"id": v.id, "filename": v.filename, "seconds": v.video_duration, "thumbnail_url": _thumbnail_url(v)}
             for v in videos]
    return templates.TemplateResponse(request, "ghost_town.html", {"clips": clips, "limit": SHORT_CLIP_SECONDS})


def _video(session: Session, photo_id: int) -> Photo:
    photo = session.get(Photo, photo_id)
    if photo is None or photo.is_deleted or photo.is_missing or photo.scan_status != "VIDEO":
        raise HTTPException(404, "Video not available")
    if not Path(photo.path).is_file():
        raise HTTPException(404, "The video file wasn't found -- is the drive connected?")
    return photo


@router.get("/video-still/{photo_id}")
def video_still_page(request: Request, photo_id: int, session: Session = Depends(get_session)):
    photo = session.get(Photo, photo_id)
    name = photo.filename if photo is not None else "Video"
    return templates.TemplateResponse(request, "video_still.html", {"photo_id": photo_id, "filename": name})


class Span(BaseModel):
    start: float | None = Field(None, ge=0)
    end: float | None = Field(None, ge=0)


def _span(body: Span) -> tuple[float, float] | None:
    if body.start is None or body.end is None:
        return None
    if body.end <= body.start:
        raise HTTPException(400, "The end must be after the start.")
    return body.start, body.end


def _frames(prepared: video_still.Prepared, photo_id: int) -> list[dict]:
    usable = video_still._usable(prepared)
    return [{"position": k, "index": index, "seconds": round(prepared.seconds(k), 3),
             "moving": round(prepared.moving[k], 4), "lined_up": usable[k],
             "url": f"/api/video-still/{photo_id}/frames/{k}.jpg?s={prepared.stamp[1]:.0f}-{index}"}
            for k, index in enumerate(prepared.indices)]


def _guard_busy() -> None:
    if video_still.busy():
        raise HTTPException(409, "Another still is being made. Try again when it's done.")


def _people(config: AppConfig) -> dict:
    downloads = first_run.downloads.status()
    item = next((i for i in downloads["items"] if i["key"] == "people"), None)
    return {**people_model.status(config), "enabled": model_switches.enabled(config, "people"), "download": item}


@router.get("/api/video-still/people-model")
def people_status(config: AppConfig = Depends(get_config)):
    return _people(config)


@router.post("/api/video-still/people-model")
def people_download(config: AppConfig = Depends(get_config)):
    """Download the model that outlines people (6 MB), in the background; GET shows the
    progress. Only on the user's click on the still page."""
    try:
        first_run.downloads.start(config, ["people"])
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _people(config)


@router.post("/api/video-still/{photo_id}/prepare")
def prepare(photo_id: int, body: Span, session: Session = Depends(get_session),
            config: AppConfig = Depends(get_config)):
    """Read and line up the frames of the chosen part of the video (all of a short
    clip, otherwise its first seconds)."""
    photo = _video(session, photo_id)
    _guard_busy()
    try:
        prepared = video_still.prepare(photo.path, _span(body), people_model.outliner(config))
    except (video_still.StillError, VideoError) as exc:
        raise HTTPException(422, str(exc)) from exc
    duration = prepared.frame_count / prepared.fps if prepared.fps > 0 else 0.0
    return {
        "filename": photo.filename, "width": prepared.width, "height": prepared.height,
        "work": list(prepared.work_size), "fps": round(prepared.fps, 3), "frame_count": prepared.frame_count,
        "duration": round(duration, 3), "span": [round(x, 3) for x in prepared.span],
        "frames": _frames(prepared, photo_id), "base": prepared.base, "elapsedMs": prepared.prepare_ms,
        "people": {**_people(config), "used": prepared.people is not None},
    }


@router.get("/api/video-still/{photo_id}/frames/{position}.jpg")
def frame(photo_id: int, position: int, session: Session = Depends(get_session)):
    """One of the frames read, at working size (for choosing the base and painting)."""
    photo = _video(session, photo_id)
    prepared = video_still._prepared
    if prepared is None or prepared.path != photo.path or not 0 <= position < len(prepared.frames):
        raise HTTPException(404, "That frame isn't read (any more): open the video again.")
    ok, data = cv2.imencode(".jpg", prepared.frames[position], [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise HTTPException(500, "Couldn't encode the frame")
    return Response(data.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


_DATA_URL = re.compile(r"^data:image/png;base64,(.+)$", re.S)


def _painted(data_url: str | None, size: tuple[int, int]) -> np.ndarray | None:
    """A painted mask from the page (PNG, anything not transparent counts), at working size."""
    if not data_url:
        return None
    match = _DATA_URL.match(data_url)
    if not match:
        raise HTTPException(400, "The painted mask isn't a PNG.")
    try:
        image = cv2.imdecode(np.frombuffer(base64.b64decode(match.group(1)), np.uint8), cv2.IMREAD_UNCHANGED)
    except ValueError:
        image = None
    if image is None:
        raise HTTPException(400, "The painted mask can't be read.")
    alpha = image[..., 3] if image.ndim == 3 and image.shape[2] == 4 else (image if image.ndim == 2 else image.max(axis=2))
    w, h = size
    if alpha.shape != (h, w):
        alpha = cv2.resize(alpha, (w, h), interpolation=cv2.INTER_NEAREST)
    mask = alpha > 0
    return mask if mask.any() else None


class ComposeRequest(Span):
    base: int = Field(..., ge=0)
    add: str | None = None    # painted "remove this" (PNG data URL)
    keep: str | None = None   # painted "keep this"
    whole: bool = False       # add/keep are things clicked: each goes entirely or not at all


@router.post("/api/video-still/{photo_id}/compose")
def compose(photo_id: int, body: ComposeRequest, session: Session = Depends(get_session),
            config: AppConfig = Depends(get_config)):
    photo = _video(session, photo_id)
    _guard_busy()
    try:
        prepared = video_still.current(photo.path, _span(body), people_model.outliner(config))
        size = prepared.work_size
        report = video_still.compose(photo.path, body.base, _painted(body.add, size), _painted(body.keep, size),
                                     _span(body), body.whole)
    except (video_still.StillError, VideoError) as exc:
        raise HTTPException(422, str(exc)) from exc
    stem = Path(photo.filename).stem
    run = report["run"]
    files = {name: f"/api/video-still/runs/{run}/{name}" for name in video_still.RESULT_FILES}
    if report["crop"] is None:
        files.pop("crop.png")
    report["files"] = files
    report["downloads"] = {
        "result": f"{files['result.png']}?download={stem}_{'partial' if report['uncoveredPixels'] else 'clean'}.png",
        **({"crop": f"{files['crop.png']}?download={stem}_crop.png"} if report["crop"] else {}),
    }
    return report


class SaveRequest(BaseModel):
    run: str
    which: str = Field("result", pattern="^(result|crop)$")


@router.post("/api/video-still/{photo_id}/save")
def save(photo_id: int, body: SaveRequest, session: Session = Depends(get_session),
         config: AppConfig = Depends(get_config)):
    """Save the still next to the video, as a new file (never replacing one), and add it
    to the library."""
    photo = _video(session, photo_id)
    path = video_still.run_file(body.run, f"{body.which}.png")
    if path is None:
        raise HTTPException(404, "This result is gone (results are only kept for a while). Make it again.")
    stem = Path(photo.filename).stem
    kind = "crop" if body.which == "crop" else ("partial" if _has_gap(path) else "still")
    result = safe_file_operations.save_new_file(path, Path(photo.path).parent, f"{stem}_{kind}", ".png")
    if not result.success:
        raise HTTPException(422, result.error_message)
    saved = Path(result.path)
    in_library = False
    if not scan_controller.is_running():  # a scan running now would add it itself
        try:
            stat = saved.stat()
            status = process_file(session, config, DiscoveredFile(
                path=str(saved), filename=saved.name, directory=str(saved.parent), extension=saved.suffix.lower(),
                file_size=stat.st_size, filesystem_modified_time=stat.st_mtime))
            session.commit()
            in_library = status != "error"
        except Exception:  # noqa: BLE001 - the file is saved; the next scan adds it
            session.rollback()
            logger.exception("Still from video: couldn't add %s to the library", saved)
    return {"path": str(saved), "filename": saved.name, "folder": str(saved.parent), "inLibrary": in_library}


def _has_gap(path: Path) -> bool:
    image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    return image is not None and image.ndim == 3 and image.shape[2] == 4 and bool((image[..., 3] == 0).any())


@router.get("/api/video-still/runs/{run}/{name}")
def run_file(run: str, name: str, download: str | None = Query(None)):
    path = video_still.run_file(run, name)
    if path is None:
        raise HTTPException(404, "This result is gone (results are only kept for a while). Make it again.")
    media = "image/png" if name.endswith(".png") else "image/jpeg"
    if download:
        safe = re.sub(r"[^\w.\- ]", "_", download)[:120] or name
        return FileResponse(path, media_type=media, filename=safe)
    return FileResponse(path, media_type=media, headers={"Cache-Control": "private, max-age=3600"})
