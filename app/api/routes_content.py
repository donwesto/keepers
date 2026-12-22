"""Content search ("bike" / "Fahrrad"): model setup and describing the library."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app import content_models, model_switches
from app.config import AppConfig
from app.deps import get_config, require_model
from app.scanner.content_job import content_controller, library_shas, missing
from app.scanner.job_manager import scan_controller
from app.volumes import connected_sources

router = APIRouter(prefix="/api/content", tags=["content"])


@router.get("/status")
def content_status(config: AppConfig = Depends(get_config)):
    ready = content_models.is_ready(config)
    scope = connected_sources(config.source_directories)
    return {
        "model": content_models.status(config),
        "enabled": model_switches.enabled(config, "content"),
        "job": content_controller.status(),
        "library_pictures": len(library_shas(scope)),
        "not_described": len(missing(config, scope)) if ready else None,
    }


@router.post("/setup")
def set_up(config: AppConfig = Depends(get_config)):
    """Downloads the models (about 490 MB, only on the user's explicit click) and then
    describes the library, in the background; GET /status shows the progress."""
    require_model(config, "content")
    try:
        content_controller.start(config, connected_sources(config.source_directories),
                                 download=not content_models.is_ready(config))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return content_controller.status()


@router.post("/index")
def index_library(config: AppConfig = Depends(get_config)):
    """Describes the library photos that have no vector yet (also runs after scans)."""
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is running; content search catches up by itself when it's done.")
    require_model(config, "content")
    if not content_models.is_ready(config):
        raise HTTPException(409, "Content search isn't set up yet.")
    try:
        content_controller.start(config, connected_sources(config.source_directories))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return content_controller.status()
