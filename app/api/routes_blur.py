"""Blur checks: comparing them on the user's verdicts, and the learned check."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import AppConfig
from app import model_switches
from app.deps import get_config, get_session, require_model
from app.scanner.blur_evaluation import evaluate_blur_checks
from app.scanner.blur_job import blur_controller, is_trained, read_meta, relabel
from app.scanner.job_manager import scan_controller
from app.volumes import connected_sources

router = APIRouter(prefix="/api/blur", tags=["blur"])


@router.post("/evaluate")
def evaluate(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Compares the old and the new blur check with the user's sharp/blurry verdicts.
    A POST because it measures (and stores) the new sharpness value for judged photos
    scanned before it existed -- read from their cached previews, never written to."""
    return evaluate_blur_checks(session, config)


@router.get("/status")
def status(config: AppConfig = Depends(get_config)):
    return {
        "used_for_labels": config.blur_check,
        "enabled": model_switches.enabled(config, "blur"),
        "detail_crops": config.blur_detail_crops,
        "trained": read_meta(config),  # None until the learned check has been trained
        "job": blur_controller.status(),
    }


class CheckRequest(BaseModel):
    retrain: bool = False


@router.post("/check")
def start_check(body: CheckRequest | None = None, config: AppConfig = Depends(get_config)):
    """Trains the learned check on the verdicts (when they changed) and checks the library."""
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; the blur check starts by itself when it's done.")
    require_model(config, "blur")
    try:
        blur_controller.start(config, connected_sources(config.source_directories), retrain=bool(body and body.retrain))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return blur_controller.status()


class SettingsRequest(BaseModel):
    detail_crops: bool


@router.post("/settings")
def change_settings(body: SettingsRequest, config: AppConfig = Depends(get_config)):
    """Detail crops on/off (saved in config.json). Takes effect at the next blur check,
    which then retrains on the other kind of input."""
    if blur_controller.is_running():
        raise HTTPException(409, "The blur check is running; try again when it's done.")
    config.blur_detail_crops = body.detail_crops
    config.save()
    return {"detail_crops": config.blur_detail_crops}


class UseRequest(BaseModel):
    blur_check: Literal["texture", "learned"]


@router.post("/use")
def use_for_labels(body: UseRequest, session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Chooses which blur check sets the BLUR reason and quality labels (saved in
    config.json), and relabels every analyzed photo from its stored values right away.
    Manual labels stay as they are."""
    if body.blur_check == "learned" and not is_trained(config):
        raise HTTPException(409, "Train the learned blur check first.")
    if blur_controller.is_running():
        raise HTTPException(409, "The blur check is running; try again when it's done.")
    config.blur_check = body.blur_check
    config.save()
    changed = relabel(session, config)
    session.flush()
    return {"used_for_labels": config.blur_check, "labels_changed": changed}
