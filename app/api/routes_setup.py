"""The first-run setup screen: where the data lives, optional models, a first photo folder.

Shown instead of the library until it was finished or skipped (AppConfig.setup_done),
and reopened any time from Tools. Each step reuses what the app already has: the move
in app/storage.py (through /api/storage), the model modules' own downloads (through
app/first_run.py) and the library's source folders and scan (/api/source-directories,
/api/scan). Nothing here reads or changes a photo.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app import first_run
from app.api.routes_pages import templates
from app.config import AppConfig, home_dir
from app.deps import get_config
from app.scanner.content_job import content_controller
from app.volumes import connected_sources

router = APIRouter(tags=["setup"])


@router.get("/setup")
def setup_page(request: Request):
    return templates.TemplateResponse(request, "setup.html", {})


def _free_bytes(folder: Path) -> int | None:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None


@router.get("/api/setup")
def setup_status(config: AppConfig = Depends(get_config)):
    data_dir = config.app_support_path
    return {
        "setup_done": config.setup_done,
        "data_dir": str(data_dir),
        "default_dir": str(home_dir()),
        "is_default": data_dir == home_dir(),
        "free_bytes": _free_bytes(data_dir),
        "features": first_run.features(config),
        "downloads": first_run.downloads.status(),
        "source_directories": config.source_directories,
    }


class ModelsRequest(BaseModel):
    features: list[str]


@router.post("/api/setup/models")
def download_models(body: ModelsRequest, config: AppConfig = Depends(get_config)):
    """Download the ticked models, in the background; GET /api/setup shows the progress.
    The only network access of the setup screen, and only for what the user ticked."""
    if "content" in body.features and content_controller.is_running():
        raise HTTPException(409, "Content search is already being set up from the library; wait for it to finish.")

    def describe_library() -> None:
        if not content_controller.is_running():
            content_controller.start(config, connected_sources(config.source_directories))

    try:
        return first_run.downloads.start(config, body.features, after_content=describe_library)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


class FolderRequest(BaseModel):
    path: str


@router.post("/api/setup/folder/check")
def check_folder(body: FolderRequest, config: AppConfig = Depends(get_config)):
    """Whether a folder can be added as the first photo folder. Only looks; changes nothing."""
    problems: list[str] = []
    folder = Path(body.path).expanduser()
    if not body.path.strip():
        problems.append("Choose a folder first.")
    elif not folder.exists():
        problems.append(f"There is no folder {folder}.")
    elif not folder.is_dir():
        problems.append(f"{folder} is a file, not a folder.")
    else:
        folder = folder.resolve()
        data_dir = config.app_support_path.resolve()
        if folder == data_dir or folder in data_dir.parents:
            problems.append("That folder holds the app's own data (its thumbnails would be scanned as photos). "
                            "Choose the folder your photos are in.")
        elif data_dir in folder.parents:
            problems.append("That folder is inside the app's own data folder. Choose the folder your photos are in.")
    return {"path": str(folder), "ok": not problems, "problems": problems}


@router.post("/api/setup/complete")
def complete(config: AppConfig = Depends(get_config)):
    """Finished or skipped: the library opens from now on. Reopen it from Tools."""
    if not config.setup_done:
        config.setup_done = True
        config.save()
    return {"setup_done": True}
