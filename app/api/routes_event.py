"""Event clean-up (app/event_cleanup.py): one folder from cataloguing to deciding what to
keep, in time order."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import event_cleanup, face_models, model_switches, rotation_model
from app.api.routes_photos import bad_blur_clause
from app.config import AppConfig
from app.deps import get_config, get_session
from app.scanner import blur_job
from app.scanner.edge_blur_job import edge_blur_controller
from app.scanner.face_job import face_controller
from app.scanner.job_manager import scan_controller
from app.scanner.rotation_job import rotation_controller
from app.volumes import connected_sources

router = APIRouter(prefix="/api/event", tags=["event"])


def _scope(config: AppConfig) -> list[str]:
    return connected_sources(config.source_directories)


def _folder(folder: str) -> str:
    path = Path(folder).expanduser()
    return str(path.resolve()) if path.exists() else folder.rstrip("/")


@router.get("/folders")
def folders(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return {"folders": event_cleanup.folders(session, _scope(config)), "sources": config.source_directories}


@router.get("/status")
def status(folder: str, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    result = event_cleanup.status(config, session, _scope(config), _folder(folder), bad_blur_clause(config.bad_blur_threshold))
    result["jobs"] = {
        "scan": scan_controller.status(),
        "rotation": rotation_controller.status(),
        "blur": blur_job.blur_controller.status(),
        "faces": face_controller.status(),
        "edge_blur": edge_blur_controller.status(),
    }
    folder_path = Path(_folder(folder))
    result["in_library"] = any(folder_path == Path(d) or folder_path.is_relative_to(Path(d)) for d in config.source_directories)
    result["exists"] = folder_path.is_dir()
    return result


class FolderRequest(BaseModel):
    folder: str


@router.post("/catalogue")
def catalogue(body: FolderRequest, config: AppConfig = Depends(get_config)):
    """Adds the folder to the library if it isn't in it yet, and scans it into the
    database. Reads the photos only; nothing is edited, and no check runs yet."""
    path = Path(body.folder).expanduser()
    if not path.is_dir():
        raise HTTPException(400, f"'{body.folder}' is not an accessible folder")
    resolved = path.resolve()
    if not any(resolved == Path(d) or resolved.is_relative_to(Path(d)) for d in config.source_directories):
        config.source_directories = [d for d in config.source_directories if not Path(d).is_relative_to(resolved)]
        config.source_directories.append(str(resolved))
        config.save()
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is already running")
    try:
        job_id = scan_controller.start(config, str(resolved), checks=False)  # the checks come later
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"job_id": job_id, "folder": str(resolved)}


@router.get("/blur")
def blur_review(folder: str, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return event_cleanup.blur_review(session, _scope(config), _folder(folder))


@router.post("/blur/measure")
def measure_blur(body: FolderRequest, config: AppConfig = Depends(get_config)):
    """Measures the edges of the folder's photos scanned before the measure existed."""
    if scan_controller.is_running():
        raise HTTPException(409, "The folder is still being catalogued; try again after it.")
    try:
        edge_blur_controller.start(config, _scope(config), _folder(body.folder))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return edge_blur_controller.status()


@router.post("/checks")
def checks(body: FolderRequest, config: AppConfig = Depends(get_config)):
    """Starts the rotation, blur and face checks that are set up and not running, for
    this folder's photos only."""
    if scan_controller.is_running():
        raise HTTPException(409, "The folder is still being catalogued; the checks start by themselves after it.")
    scope = _scope(config)
    folder = _folder(body.folder)
    started, skipped = [], {}
    for name, ready, controller, start in (
        ("rotation", rotation_model.is_ready(config), rotation_controller,
         lambda: rotation_controller.start(config, scope, folder=folder)),
        ("blur", blur_job.is_trained(config) and rotation_model.is_ready(config), blur_job.blur_controller,
         lambda: blur_job.blur_controller.start(config, scope, folder=folder)),
        ("faces", face_models.is_ready(config), face_controller,
         lambda: face_controller.start(config, scope, folder=folder)),
    ):
        if not model_switches.enabled(config, name):
            skipped[name] = "turned off"
        elif not ready:
            skipped[name] = "not set up"
        elif controller.is_running():
            skipped[name] = "already running"
        else:
            try:
                start()
                started.append(name)
            except RuntimeError as exc:
                skipped[name] = str(exc)
    return {"started": started, "skipped": skipped}


@router.get("/open")
def open_events(folder: str, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return event_cleanup.open_events(session, _scope(config), _folder(folder))


@router.post("/keep-undecided")
def keep_undecided(body: FolderRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return {"photo_ids": event_cleanup.keep_undecided(session, _scope(config), _folder(body.folder))}


class MarksRequest(BaseModel):
    photo_ids: list[int]
    only: Literal["KEEP", "DELETE"] | None = None  # clear-marks: leave marks changed since


@router.post("/blur/mark")
def mark_blurred(body: MarksRequest, session: Session = Depends(get_session)):
    """Marks the ticked photos for deletion (only a mark, deleting stays the photos page's
    review-and-confirm flow); returns which, for /clear-marks to take it back."""
    return {"photo_ids": event_cleanup.mark_for_deletion(session, body.photo_ids)}


@router.post("/clear-marks")
def clear_marks(body: MarksRequest, session: Session = Depends(get_session)):
    event_cleanup.clear_marks(session, body.photo_ids, body.only)
    return {"ok": True}


@router.get("/faces")
def faces(folder: str, show_small: bool = False, session: Session = Depends(get_session),
          config: AppConfig = Depends(get_config)):
    return event_cleanup.faces_to_answer(session, _scope(config), _folder(folder), show_small)


class FaceAnswer(BaseModel):
    face_id: int
    action: Literal["person", "not", "name", "not_face", "ignore"]
    person_id: int | None = None
    name: str | None = None
    together: int | None = None  # ignored faces with the same number: one stranger


class FaceAnswers(BaseModel):
    answers: list[FaceAnswer] = Field(min_length=1, max_length=20000)


@router.post("/faces/answer")
def answer_faces(body: FaceAnswers, session: Session = Depends(get_session)):
    """One or many answers at once (a person's whole screen); returns how to take them back."""
    try:
        return {"undo": event_cleanup.answer_faces(session, [a.model_dump() for a in body.answers])}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class UndoRequest(BaseModel):
    undo: list[dict[str, Any]]


@router.post("/faces/undo")
def undo_faces(body: UndoRequest, session: Session = Depends(get_session)):
    event_cleanup.undo_faces(session, body.undo)
    return {"ok": True}


@router.get("/moments")
def moments(folder: str, gap: int = Query(event_cleanup.DEFAULT_GAP, ge=5, le=24 * 3600), show_marked: bool = False,
            session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return event_cleanup.moments(session, _scope(config), _folder(folder), bad_blur_clause(config.bad_blur_threshold), gap,
                                 hide_marked=not show_marked)
