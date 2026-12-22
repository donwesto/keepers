"""Storage: where the database lives, moving it, and its backup location (app/storage.py)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app import storage
from app.config import home_dir
from app.finder import choose_folder, reveal_in_finder

router = APIRouter(prefix="/api/storage", tags=["storage"])


def _config(request: Request):
    config = getattr(request.app.state, "config", None)
    if config is None:
        raise HTTPException(503, "The database folder isn't connected.")
    return config


def _guard(call, *args):
    try:
        return call(*args)
    except storage.StorageError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("")
def status(request: Request, size: bool = False):
    """The current locations and the running (or last) move/backup. `size` also
    measures the data folder, which walks every file in it."""
    config = getattr(request.app.state, "config", None)
    if config is None:  # the notice page asks here: look whether the drive is back
        from app.main import open_data

        if open_data(request.app):
            config = request.app.state.config
    job = storage.job_status()
    if config is None:
        return {"available": False, "missing_dir": getattr(request.app.state, "missing_data_dir", None),
                "default_dir": str(home_dir()), "job": job}
    data_dir = config.app_support_path
    return {
        "available": True,
        "data_dir": str(data_dir),
        "default_dir": str(home_dir()),
        "is_default": data_dir == home_dir(),
        "size_bytes": storage.data_size(data_dir) if size and not storage.is_moving() else None,
        "legacy_previews": storage.legacy_previews(config) if not storage.is_moving() else None,
        "backup": {
            "dir": config.backup_dir or None,
            "auto": config.backup_auto,
            "connected": storage.backup_connected(config),
            "last_sync": config.backup_last_sync or None,
        },
        "job": job,
    }


class ChooseRequest(BaseModel):
    purpose: str = "move"  # "move" | "backup"


@router.post("/choose")
def choose(body: ChooseRequest):
    """The Finder's "Choose a folder" dialog; returns the folder, or null if cancelled."""
    prompt = ("Choose where the backup should live" if body.purpose == "backup"
              else "Choose the new folder for the database")
    try:
        return {"path": choose_folder(prompt, str(Path.home()))}
    except Exception as exc:  # noqa: BLE001 - reported to the user
        raise HTTPException(500, f"Couldn't open the Finder dialog: {exc}") from exc


class FolderRequest(BaseModel):
    folder: str


@router.post("/move/check")
def move_check(body: FolderRequest, request: Request):
    return storage.check_move(_config(request), body.folder)


@router.post("/move/start")
def move_start(body: FolderRequest, request: Request):
    return _guard(storage.start_move, _config(request), body.folder)


@router.post("/cancel")
def cancel():
    storage.cancel()
    return storage.job_status()


@router.post("/backup/check")
def backup_check(body: FolderRequest, request: Request):
    return storage.check_backup(_config(request), body.folder)


class BackupRequest(BaseModel):
    folder: str | None = None  # null: remove the backup location (its files stay)
    auto: bool = True


@router.post("/backup")
def backup_set(body: BackupRequest, request: Request):
    config = _config(request)
    if storage.is_running():
        raise HTTPException(409, "Wait for the running move or backup to finish.")
    _guard(storage.set_backup, config, body.folder, body.auto)
    return status(request)


class AutoRequest(BaseModel):
    auto: bool


@router.post("/backup/auto")
def backup_auto(body: AutoRequest, request: Request):
    config = _config(request)
    config.backup_auto = bool(body.auto and config.backup_dir)
    config.save()
    return status(request)


@router.post("/backup/sync")
def backup_sync(request: Request):
    return _guard(storage.start_backup, _config(request))


class RevealRequest(BaseModel):
    which: str = "data"  # "data" | "backup"


@router.post("/legacy-previews/clear")
def clear_legacy_previews(request: Request):
    """Delete the old cache of large views. They are rendered on demand now."""
    config = _config(request)
    if storage.is_running():
        raise HTTPException(409, "Wait for the running move or backup to finish.")
    return storage.clear_legacy_previews(config)


@router.post("/reveal")
def reveal(body: RevealRequest, request: Request):
    config = _config(request)
    path = config.backup_dir if body.which == "backup" else str(config.app_support_path)
    if not path or not Path(path).exists():
        raise HTTPException(404, "That folder isn't there right now.")
    try:
        reveal_in_finder(path)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"Couldn't show it in the Finder: {exc}") from exc
    return {"ok": True}


@router.post("/retry")
def retry(request: Request):
    """After the database folder was missing at start: look for it again."""
    from app.main import open_data

    return {"available": open_data(request.app)}


@router.post("/use-default")
def use_default(request: Request):
    """The moved database can't be reached and the user wants to carry on without it:
    forget the moved location and work with the default folder again."""
    from app.config import write_data_location
    from app.main import open_data

    if getattr(request.app.state, "config", None) is not None:
        raise HTTPException(409, "The database is connected; use Move instead.")
    write_data_location(home_dir(), None)
    return {"available": open_data(request.app)}
