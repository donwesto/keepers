from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.config import AppConfig
from app.deps import get_config
from app.scanner.job_manager import scan_controller
from app.volumes import connected_sources

router = APIRouter(prefix="/api", tags=["scan"])


class SourceDirectoryRequest(BaseModel):
    path: str


def _sources(config: AppConfig) -> dict:
    # "connected": the ones whose drive is plugged in -- only their photos are in the library.
    return {"directories": config.source_directories, "connected": connected_sources(config.source_directories)}


@router.get("/source-directories")
def list_source_directories(config: AppConfig = Depends(get_config)):
    return _sources(config)


@router.post("/source-directories")
def add_source_directory(body: SourceDirectoryRequest, config: AppConfig = Depends(get_config)):
    path = Path(body.path).expanduser()
    if not path.exists():
        raise HTTPException(400, f"Path does not exist: {path}")
    if not path.is_dir():
        raise HTTPException(400, f"Path is not a directory: {path}")
    resolved = path.resolve()
    if any(resolved == Path(d) or resolved.is_relative_to(Path(d)) for d in config.source_directories):
        return _sources(config)  # already covered by a source folder
    # A parent folder covers everything below it, so it replaces any sources inside it.
    config.source_directories = [d for d in config.source_directories if not Path(d).is_relative_to(resolved)]
    config.source_directories.append(str(resolved))
    config.save()
    return _sources(config)


@router.delete("/source-directories")
def remove_source_directory(body: SourceDirectoryRequest, config: AppConfig = Depends(get_config)):
    """Removes a directory from the configured list only -- never touches its files."""
    resolved = str(Path(body.path).expanduser().resolve())
    config.source_directories = [d for d in config.source_directories if d != resolved]
    config.save()
    return _sources(config)


class ScanRequest(BaseModel):
    root_path: str
    checks: bool = True  # False: catalogue only, the checks are left for the event clean-up


@router.post("/scan")
def start_scan(body: ScanRequest, config: AppConfig = Depends(get_config)):
    path = Path(body.root_path).expanduser()
    if not path.exists() or not path.is_dir():
        raise HTTPException(400, f"'{body.root_path}' is not an accessible directory")
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is already running")
    try:
        job_id = scan_controller.start(config, str(path.resolve()), checks=body.checks)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"job_id": job_id, "status": "RUNNING"}


@router.post("/scan/pause")
def pause_scan():
    scan_controller.pause()
    return scan_controller.status()


@router.post("/scan/resume")
def resume_scan(config: AppConfig = Depends(get_config)):
    if scan_controller.is_running():
        raise HTTPException(409, "A scan is already running")
    try:
        scan_controller.resume(config)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return scan_controller.status()


@router.post("/scan/cancel")
def cancel_scan():
    scan_controller.cancel()
    return scan_controller.status()


@router.get("/scan/status")
def scan_status():
    return scan_controller.status()
