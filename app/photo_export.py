"""The viewer's Export: copies of the shown photos in a new folder at a place the user
picks. Runs in the background, one export at a time; the page follows status().

Every write goes through app/safe_file_operations.py. The originals are only read."""

from __future__ import annotations

import datetime
import errno
import logging
import os
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path

from app.safe_file_operations import CopyStopped, copy_to_new_file, make_new_folder, remove_empty_folder

logger = logging.getLogger("keepers.app")

LISTED_FAILURES = 20  # how many failed files the page gets by name


@dataclass
class _Job:
    state: str = "IDLE"  # IDLE | RUNNING | DONE | CANCELLED | ERROR (stopped early)
    total: int = 0
    copied: int = 0
    failed: list[dict] = field(default_factory=list)
    folder: str | None = None
    message: str = ""
    stop: bool = False


_lock = threading.Lock()
_job = _Job()


def status() -> dict:
    job = _job
    return {"state": job.state, "total": job.total, "copied": job.copied, "failed_count": len(job.failed),
            "failed": job.failed[:LISTED_FAILURES], "folder": job.folder, "message": job.message}


def is_running() -> bool:
    return _job.state == "RUNNING"


def cancel() -> None:
    _job.stop = True


def free_space(folder: str) -> int:
    return shutil.disk_usage(folder).free


def _is_inside(folder: Path, root: Path) -> bool:
    # samefile, not a comparison of names: upper/lower case and links don't matter then.
    for part in (folder, *folder.parents):
        try:
            if os.path.samefile(part, root):
                return True
        except OSError:  # e.g. a library folder on a drive that isn't connected
            return False
    return False


def problem_with(folder: str, library_folders: list[str], data_folder: str, size: int) -> str | None:
    """Why copies of `size` bytes can't go into `folder`, or None."""
    target = Path(folder).resolve()
    if not target.is_dir():
        return f"The folder isn't there (any more): {folder}"
    for root in library_folders:
        if _is_inside(target, Path(root)):
            return (f"This place is inside your library folder {root}: the next scan would add the copies "
                    "as duplicates. Choose another place.")
    if _is_inside(target, Path(data_folder)):
        return "This place is inside the app's own data folder. Choose another place."
    free = free_space(str(target))
    if size > free:
        return f"Not enough space there: the copies need {size / 1e9:.1f} GB, {free / 1e9:.1f} GB are free."
    return None


def start(files: list[tuple[str, str]], parent: str) -> None:
    """Copy the (path, filename) files into a new folder in `parent`. RuntimeError while
    another export runs."""
    global _job
    with _lock:
        if is_running():
            raise RuntimeError("Another export is still running")
        _job = job = _Job(state="RUNNING", total=len(files))
        threading.Thread(target=_run, args=(job, files, Path(parent)), daemon=True).start()


def _run(job: _Job, files: list[tuple[str, str]], parent: Path) -> None:
    state = "ERROR"
    try:
        folder = make_new_folder(parent, f"Keepers export {datetime.date.today():%Y-%m-%d}")
        job.folder = str(folder)
        state = _copy_all(job, files, folder)
        if not job.copied:
            remove_empty_folder(folder)
            job.folder = None
    except Exception as exc:  # noqa: BLE001 - reported in the page, never crashes the app
        logger.exception("Export failed")
        job.message = f"The export stopped: {exc}"
    logger.info("Export to %s: %s, %d of %d copied, %d failed", job.folder, state, job.copied, job.total, len(job.failed))
    job.state = state  # last: the page reads the rest once this isn't RUNNING any more


def _copy_all(job: _Job, files: list[tuple[str, str]], folder: Path) -> str:
    for path, filename in files:
        if job.stop:
            return "CANCELLED"
        try:
            copy_to_new_file(Path(path), folder, lambda: job.stop)
            job.copied += 1
        except CopyStopped:
            return "CANCELLED"
        except OSError as exc:
            logger.warning("Export: couldn't copy %s: %s", path, exc)
            # What would fail for every other file too ends the export.
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                job.message = "The disk is full, so the export stopped."
                return "ERROR"
            if not folder.is_dir():
                job.message = "The folder for the copies can't be reached any more, so the export stopped."
                return "ERROR"
            missing = isinstance(exc, FileNotFoundError)
            job.failed.append({"filename": filename,
                               "error": "the original wasn't found" if missing else (exc.strerror or str(exc))})
    return "DONE"
