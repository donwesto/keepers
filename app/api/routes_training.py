"""The training center (app/training.py): status, judging queues, answers, retraining
and going back to an earlier version, per model."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import keywords, model_switches, training
from app.config import AUTO_RETRAIN_CHOICES, AppConfig
from app.db.models import Photo
from app.deps import get_config, get_session
from app.volumes import connected_sources

router = APIRouter(prefix="/api/training", tags=["training"])

MODELS = ("rotation", "blur", "faces", "keywords")
_STATUS = {
    "rotation": training.rotation_status,
    "blur": training.blur_status,
    "faces": training.faces_status,
    "keywords": training.keywords_status,
}


def _scope(config: AppConfig) -> list[str]:
    return connected_sources(config.source_directories)


def _model(model: str) -> str:
    if model not in MODELS:
        raise HTTPException(404, f"Unknown model {model!r}")
    return model


class AutoRetrainRequest(BaseModel):
    after: int  # 0 = off, else 20 / 40 / 60 new answers


@router.get("/settings")
def get_settings(config: AppConfig = Depends(get_config)):
    return {"auto_retrain_after": config.auto_retrain_after, "choices": list(AUTO_RETRAIN_CHOICES)}


@router.post("/settings")
def set_settings(body: AutoRetrainRequest, config: AppConfig = Depends(get_config)):
    """Automatic retraining: off (default) or after 20 / 40 / 60 new answers."""
    if body.after not in AUTO_RETRAIN_CHOICES:
        raise HTTPException(400, f"Choose one of {list(AUTO_RETRAIN_CHOICES)}")
    config.auto_retrain_after = body.after
    config.save()
    return get_settings(config)


@router.get("/{model}/status")
def status(model: str, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return {**_STATUS[_model(model)](config, session, _scope(config)), "enabled": model_switches.enabled(config, model)}


@router.get("/{model}/details")
def details(model: str, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Performance metrics of the model in use and the thresholds behind its suggestions."""
    return training.DETAILS[_model(model)](config, session, _scope(config))


@router.get("/rotation/queue")
def rotation_queue(min_confidence: float = Query(0.3, ge=0.0, le=0.99), session: Session = Depends(get_session),
                   config: AppConfig = Depends(get_config)):
    return {"items": training.rotation_queue(config, session, _scope(config), min_confidence)}


@router.get("/blur/queue")
def blur_queue(mode: str = Query("find"), session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """mode: find (most likely bad blur first), unsure, recheck (earlier "blurry" verdicts)."""
    try:
        return {"items": training.blur_queue(config, session, _scope(config), mode)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class ThresholdRequest(BaseModel):
    value: float


@router.post("/blur/threshold")
def blur_threshold(body: ThresholdRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """The bad-blur filter's threshold (the "Bad blur" collection on the photos page)."""
    return training.set_bad_blur_threshold(config, session, _scope(config), body.value)


@router.get("/faces/people")
def faces_people(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return training.faces_people(session, _scope(config))


@router.get("/faces/unsure")
def faces_unsure(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return training.faces_unsure(session, _scope(config))


@router.get("/faces/queue")
def faces_queue(person: int, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    try:
        return training.faces_queue(session, _scope(config), person)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/keywords/list")
def keywords_list(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    return {"keywords": training.keywords_list(config, session)}


@router.get("/keywords/queue")
def keywords_queue(keyword: str, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    if keyword not in keywords.BY_KEY:
        raise HTTPException(404, "Unknown keyword")
    return {"items": training.keywords_queue(config, session, _scope(config), keyword)}


class AnswerRequest(BaseModel):
    answer: str
    photo_id: int | None = None
    face_id: int | None = None
    person_id: int | None = None
    not_people: list[int] | None = None  # faces: none of these people either
    keyword: str | None = None
    confidence: float | None = None  # what the model said, kept with the answer
    score: float | None = None


@router.post("/{model}/answer")
def answer(model: str, body: AnswerRequest, session: Session = Depends(get_session),
           config: AppConfig = Depends(get_config)):
    """Records one answer; returns how to take it back, and whether it started a retraining."""
    model = _model(model)
    try:
        if model == "rotation":
            token = training.rotation_answer(session, body.photo_id, body.answer, body.confidence)
        elif model == "blur":
            token = training.blur_answer(session, body.photo_id, body.answer)
        elif model == "faces":
            token = training.faces_answer(session, body.face_id, body.person_id, body.answer, body.not_people)
        else:
            photo = session.get(Photo, body.photo_id)
            if photo is None or not photo.sha256:
                raise LookupError("No such photo")
            token = {"decision_id": keywords.answer(session, photo.id, photo.sha256, body.keyword or "",
                                                    body.answer == "yes", body.score)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc
    session.commit()  # counted before deciding whether to retrain
    retrained = training.retrain_if_due(config, session, _scope(config), model, status(model, session, config))
    return {"undo": token, "retrained": retrained}


class UndoRequest(BaseModel):
    undo: dict[str, Any]


@router.post("/{model}/undo")
def undo(model: str, body: UndoRequest, session: Session = Depends(get_session)):
    try:
        training.undo(session, _model(model), body.undo)
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@router.post("/{model}/retrain")
def retrain(model: str, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    try:
        training.retrain(config, session, _scope(config), _model(model))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return status(model, session, config)


class RollbackRequest(BaseModel):
    version: int


@router.post("/{model}/rollback")
def rollback(model: str, body: RollbackRequest, session: Session = Depends(get_session),
             config: AppConfig = Depends(get_config)):
    try:
        training.roll_back(config, session, _scope(config), _model(model), body.version)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return status(model, session, config)
