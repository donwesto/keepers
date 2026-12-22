"""Rotation checking: model status, the one-time model download, and running a check."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app import model_switches, rotation_model
from app.config import AppConfig
from app.deps import get_config, require_model
from app.scanner.job_manager import scan_controller
from app.scanner.rotation_job import META_FILE, rotation_controller
from app.volumes import connected_sources

router = APIRouter(prefix="/api/rotation", tags=["rotation"])


@router.get("/status")
def rotation_status(config: AppConfig = Depends(get_config)):
    try:
        model_info = json.loads((config.models_dir / META_FILE).read_text())
    except (FileNotFoundError, ValueError):
        model_info = None
    return {
        "model": rotation_model.status(config),
        "enabled": model_switches.enabled(config, "rotation"),
        "trained": model_info,  # None until the first check has trained on this library
        "job": rotation_controller.status(),
        "thresholds": {"default": config.rotation_threshold, "upside_down": config.rotation_threshold_180},
    }


@router.post("/model/download")
def download_model(config: AppConfig = Depends(get_config)):
    """Fetch the 14 MB model once -- only ever on the user's explicit click."""
    if rotation_model.is_ready(config):
        return rotation_model.status(config)
    try:
        rotation_model.download(config)
    except Exception as exc:  # noqa: BLE001 - network or fingerprint problem, shown to the user
        raise HTTPException(502, f"Couldn't download the model: {exc}") from exc
    return rotation_model.status(config)


class CheckRequest(BaseModel):
    retrain: bool = False


@router.post("/check")
def start_check(body: CheckRequest | None = None, config: AppConfig = Depends(get_config)):
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; the rotation check starts by itself when it's done.")
    require_model(config, "rotation")
    if not rotation_model.is_ready(config):
        raise HTTPException(409, "The rotation model isn't installed yet.")
    try:
        rotation_controller.start(config, connected_sources(config.source_directories), retrain=bool(body and body.retrain))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return rotation_controller.status()
