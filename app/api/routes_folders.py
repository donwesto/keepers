"""Pick a folder to add: browse the Mac's folders inside the app, or use the Finder's
own "Choose a folder" dialog. Read-only: folders are only listed, never changed."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import SUPPORTED_EXTENSIONS, AppConfig
from app.db.crud import directory_within, photo_is_present
from app.db.models import Photo
from app.deps import get_config, get_session
from app.finder import choose_folder
from app.scanner.discovery import is_package

router = APIRouter(prefix="/api/folders", tags=["folders"])


def _places() -> list[dict]:
    """Starting points: home, Pictures, and every connected drive."""
    home = Path.home()
    places = [{"name": "Home", "path": str(home), "kind": "home"}]
    if (home / "Pictures").is_dir():
        places.append({"name": "Pictures", "path": str(home / "Pictures"), "kind": "pictures"})
    volumes = Path("/Volumes")
    if volumes.is_dir():
        for entry in sorted(volumes.iterdir(), key=lambda p: p.name.lower()):
            # Skip the startup disk's own entry (a link back to "/").
            if entry.name.startswith(".") or os.path.realpath(entry) == "/" or not os.path.ismount(entry):
                continue
            places.append({"name": entry.name, "path": str(entry), "kind": "drive"})
    return places


def _within(path: str, roots: list[str]) -> bool:
    return any(path == r.rstrip("/") or path.startswith(r.rstrip("/") + "/") for r in roots)


@router.get("/browse")
def browse(
    path: str | None = Query(None),
    session: Session = Depends(get_session),
    config: AppConfig = Depends(get_config),
):
    folder = Path(path).expanduser() if path else Path.home()
    try:
        folder = folder.resolve(strict=True)
    except (FileNotFoundError, RuntimeError):
        raise HTTPException(404, f"Folder not found: {path}") from None
    if not folder.is_dir():
        raise HTTPException(400, f"Not a folder: {folder}")

    subfolders, image_count = [], 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if not is_package(entry.path):  # packages, not folders
                        subfolders.append(entry.name)
                elif Path(entry.name).suffix.lower() in SUPPORTED_EXTENSIONS:
                    image_count += 1
    except PermissionError:
        raise HTTPException(403, f"macOS doesn't allow reading {folder}") from None

    # Which subfolders already hold scanned photos, in one query for the whole branch.
    known_dirs = set(session.execute(
        select(Photo.directory).where(photo_is_present(), directory_within(str(folder))).distinct()
    ).scalars())
    sources = config.source_directories

    def status(p: str) -> str | None:
        if _within(p, sources):
            return "library"
        if any(d == p or d.startswith(p + "/") for d in known_dirs):
            return "scanned"
        return None

    folders = [
        {"name": name, "path": str(folder / name), "status": status(str(folder / name))}
        for name in sorted(subfolders, key=str.lower)
    ]
    return {
        "path": str(folder),
        "name": folder.name or str(folder),
        "parent": str(folder.parent) if folder.parent != folder else None,
        "status": status(str(folder)),
        "image_count": image_count,
        "folders": folders,
        "places": _places(),
    }


class ChooseRequest(BaseModel):
    start: str | None = None


@router.post("/choose")
def choose(body: ChooseRequest):
    """Open the Finder's "Choose a folder" dialog on this Mac and wait for the answer."""
    start = body.start if body.start and Path(body.start).is_dir() else str(Path.home())
    try:
        chosen = choose_folder("Choose a folder to add to the library", start)
    except Exception as exc:  # noqa: BLE001 - reported to the user
        raise HTTPException(500, f"Couldn't open the Finder dialog: {exc}") from exc
    return {"path": chosen}
