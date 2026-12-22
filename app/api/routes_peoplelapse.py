"""PeopleLapse (app/peoplelapse.py): one person through the years, as a video."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import face_labels, face_models, model_switches, peoplelapse
from app.config import AppConfig
from app.deps import get_config, get_session, require_model
from app.volumes import connected_sources

router = APIRouter(prefix="/api/peoplelapse", tags=["peoplelapse"])


def _scope(config: AppConfig) -> list[str]:
    return connected_sources(config.source_directories)


class LapseRequest(BaseModel):
    person_id: int
    start: int | None = Field(None, ge=1900, le=2200)
    end: int | None = Field(None, ge=1900, le=2200)
    seconds_per_photo: float = Field(0.5, ge=0.05, le=30)
    total_seconds: float = Field(30, ge=0.1, le=3600)
    spacing: Literal["any", "day", "week", "month"] = "day"
    newest_first: bool = False
    strictness: Literal["strict", "normal", "loose"] = "strict"
    yaw: float = Field(0.0, ge=-1, le=1)
    pitch: float = Field(peoplelapse.FRONTAL_PITCH, ge=0, le=2)
    format: Literal["square", "landscape", "portrait"] = "landscape"
    framing: Literal["close", "medium", "wide"] = "medium"
    exclude: list[int] = []
    include: list[int] = []


def _params(body: LapseRequest) -> peoplelapse.Params:
    return peoplelapse.Params(**body.model_dump())


@router.get("/people")
def people(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    listed = sorted(face_labels.people(session, _scope(config)), key=lambda p: (not p["favorite"], -p["photos"], p["name"].lower()))
    return {"ready": face_models.is_ready(config), "enabled": model_switches.enabled(config, "faces"), "people": listed}


@router.post("/plan")
def plan(body: LapseRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return peoplelapse.plan(session, _scope(config), _params(body))


@router.post("/read-faces")
def read_faces(body: LapseRequest, config: AppConfig = Depends(get_config)):
    require_model(config, "faces")
    if not face_models.is_ready(config):
        raise HTTPException(409, "Set up face search first.")
    try:
        peoplelapse.controller.start(peoplelapse.read_measures, config, _scope(config), _params(body))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return peoplelapse.controller.status()


@router.post("/render")
def render(body: LapseRequest, config: AppConfig = Depends(get_config)):
    try:
        peoplelapse.controller.start(peoplelapse.render_video, config, _scope(config), _params(body))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return peoplelapse.controller.status()


@router.get("/status")
def status():
    return peoplelapse.controller.status()


@router.get("/frame/{face_id}")
def frame(face_id: int, format: Literal["square", "landscape", "portrait"] = "landscape",
          framing: Literal["close", "medium", "wide"] = "medium",
          session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    try:
        data = peoplelapse.frame_preview(session, _scope(config), face_id, format, framing)
    except (LookupError, OSError) as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(data, media_type="image/jpeg")


@router.get("/videos/{name}")
def video(name: str, download: bool = False):
    """The video just made (it only exists temporarily). Played in the page; saved only
    when the user downloads it."""
    path = peoplelapse.video_path(name)
    if path is None:
        raise HTTPException(404, "No such video (it is only kept until the next one is made)")
    if download:
        return FileResponse(path, media_type="video/mp4", filename=name)
    return FileResponse(path, media_type="video/mp4")
