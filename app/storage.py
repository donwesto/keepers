"""Where the app's data lives: moving it, and keeping a backup copy up to date.

"The data" is the whole data folder: the database, config.json, thumbnails, previews,
models, per-photo features, face crops, videos and logs. Source photos are never part
of it and are never touched here.

Move: everything is copied to the new place and verified there; only then does the app
switch over, and only after that is the old copy removed. A failed or cancelled move
leaves the old place exactly as it was. While a move runs, the app answers nothing else
(see the gate in app/main.py), so nothing can change underneath the copy.

Backup: the lead copy is the one the app works with; the backup is a mirror of it that
is only ever written here, never read by the app. Files that changed are copied, files
that are gone from the lead are removed from the backup. That removal only ever happens
inside a folder carrying this app's marker file, so pointing the backup at the wrong
folder can never delete someone's files.
"""

from __future__ import annotations

import datetime
import errno
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from app.config import DB_FILENAME, LOCATION_FILE, AppConfig, home_dir, write_data_location
from app.db.session import dispose_engine, init_engine
from app.legacy_name import OLD_BACKUP_FOLDER_NAME, OLD_BACKUP_MARKER, OLD_DATA_FOLDER_NAME
from app.logging_setup import setup_logging
from app.safe_file_operations import remove_app_data_file, remove_cached_image

logger = logging.getLogger("keepers.app")

DATA_FOLDER_NAME = "Keepers"
BACKUP_FOLDER_NAME = "Keepers Backup"
BACKUP_MARKER = ".keepers-backup.json"
AUTO_BACKUP_EVERY = datetime.timedelta(hours=24)

LEGACY_PREVIEWS = "previews"  # large views earlier versions stored; they are rendered on demand now
_DB_FILES = {DB_FILENAME, f"{DB_FILENAME}-wal", f"{DB_FILENAME}-shm", f"{DB_FILENAME}-journal"}
# Never copied as plain files: the database (copied consistently instead), the pointer
# to the data folder, the backup's marker, and anything half-written.
_SKIP_TOP = _DB_FILES | {LOCATION_FILE, BACKUP_MARKER}
_IGNORED_WHEN_EMPTY = {".DS_Store", LOCATION_FILE}
_MTIME_SLACK_S = 2.0  # exFAT/FAT drives store times in 2-second steps
# Caches the app can rebuild from the photos. In the backup they are written straight to
# their real name (one file creation instead of a temporary file plus a rename: on a slow
# drive each costs milliseconds), with the modified time set last: a file cut short keeps
# another size or time and is simply copied again by the next sync.
_CACHE_FOLDERS = {"thumbnails", "face_crops", "content_embeddings", "blur_crop_features", "rotation_features"}
# Files copied at the same time. A sync is bound by the cost of creating each small file on
# the backup drive, not by bandwidth; measured on an external USB hard disk 4-8 copies at
# once did best and alike (more did not help), so the gentler 4.
BACKUP_WORKERS = 4


class StorageError(Exception):
    """Something the user can fix (no space, folder not empty, ...): shown as it is."""


class _Cancelled(Exception):
    pass


# --- Job state: one move or backup at a time -------------------------------------------

@dataclass
class Job:
    kind: str = ""  # "move" | "backup"
    state: str = "idle"  # idle | running | done | failed | cancelled
    phase: str = ""
    target: str = ""
    done_bytes: int = 0
    total_bytes: int = 0
    done_files: int = 0
    total_files: int = 0
    message: str = ""
    error: str = ""
    copy_started: float = 0.0  # time.monotonic() when copying began; 0 when not copying


_lock = threading.Lock()
_progress_lock = threading.Lock()  # the copy threads count done files/bytes under it
_job = Job()
_cancel = threading.Event()
_source_roots: tuple[str, ...] = ()  # the user's photo folders: nothing in them is ever removed


def _remove(path: Path, root: Path) -> None:
    """Remove one of this app's own data files below `root` (see safe_file_operations)."""
    remove_app_data_file(path, root, _source_roots)


def job_status() -> dict:
    """The job, plus (while files are being copied) its speed and a rough time left."""
    status = asdict(_job)
    started = status.pop("copy_started")
    status.update(files_per_s=None, bytes_per_s=None, eta_s=None)
    elapsed = time.monotonic() - started if started else 0.0
    if _job.state == "running" and elapsed >= 1 and status["done_files"]:
        files_rate = status["done_files"] / elapsed
        bytes_rate = status["done_bytes"] / elapsed
        status["files_per_s"], status["bytes_per_s"] = round(files_rate, 1), round(bytes_rate)
        # Small files cost per file, big ones per byte: the slower of the two estimates.
        left_files = max(0, status["total_files"] - status["done_files"]) / files_rate
        left_bytes = max(0, status["total_bytes"] - status["done_bytes"]) / bytes_rate if bytes_rate else 0.0
        status["eta_s"] = round(max(left_files, left_bytes))
    return status


def is_running() -> bool:
    return _job.state == "running"


def is_moving() -> bool:
    return _job.state == "running" and _job.kind == "move"


def cancel() -> None:
    _cancel.set()


def _begin(kind: str, target: Path, config: AppConfig) -> None:
    global _job, _source_roots
    with _lock:
        if _job.state == "running":
            raise StorageError("The database is already being moved or backed up; wait for that to finish.")
        _cancel.clear()
        _source_roots = tuple(config.source_directories)
        _job = Job(kind=kind, state="running", phase="Preparing", target=str(target))


def _check_cancel() -> None:
    if _cancel.is_set():
        raise _Cancelled


# --- Folders and files -------------------------------------------------------------------

def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _is_within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _is_empty(folder: Path) -> bool:
    """A folder that doesn't exist yet, or holds nothing of substance."""
    if not folder.exists():
        return True
    if not folder.is_dir():
        return False
    return all(entry.name in _IGNORED_WHEN_EMPTY for entry in os.scandir(folder))


def _nearest_existing(path: Path) -> Path:
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(_nearest_existing(path)).free


def _list_files(root: Path) -> dict[str, tuple[int, float]]:
    """Every data file under root: relative path -> (size, modified time). Leaves out
    the database files (copied consistently, separately) and half-written files."""
    files: dict[str, tuple[int, float]] = {}
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except FileNotFoundError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if folder == root and entry.name == LEGACY_PREVIEWS:
                    continue  # no longer used, and the biggest folder: neither moved nor backed up
                stack.append(Path(entry.path))
                continue
            name = entry.name
            if name == ".DS_Store" or name.endswith((".tmp", ".part")):
                continue
            if folder == root and name in _SKIP_TOP:
                continue
            stat = entry.stat()
            files[os.path.relpath(entry.path, root)] = (stat.st_size, stat.st_mtime)
    return files


def legacy_previews(config: AppConfig) -> dict | None:
    """The old cache of large views, if it is still there: how much room it takes."""
    folder = config.app_support_path / LEGACY_PREVIEWS
    if not folder.is_dir():
        return None
    count = size = 0
    for entry in os.scandir(folder):
        if entry.is_file() and entry.name.endswith(".jpg"):
            count += 1
            size += entry.stat().st_size
    return {"files": count, "bytes": size}


def clear_legacy_previews(config: AppConfig) -> dict:
    """Deletes the old cache of large views (only .jpg files directly in it, through
    safe_file_operations), then the folder if it is empty. Nothing reads it any more."""
    folder = config.app_support_path / LEGACY_PREVIEWS
    freed = removed = 0
    if folder.is_dir():
        for entry in list(os.scandir(folder)):
            if entry.is_file() and entry.name.endswith(".jpg"):
                freed += remove_cached_image(Path(entry.path), (folder,))
                removed += 1
        _remove_empty_dirs(folder)
    return {"files": removed, "bytes": freed}


def data_size(folder: Path) -> int:
    """Bytes the data folder holds, database included."""
    total = sum(size for size, _ in _list_files(folder).values())
    for name in _DB_FILES:
        try:
            total += (folder / name).stat().st_size
        except (OSError, ValueError):
            pass
    return total


def _copy_file(source: Path, dest: Path) -> None:
    """Copied under a temporary name and swapped in, so a file never sits half-written
    under its real name. Keeps the modified time (how the backup spots changes)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f".{dest.name}.part")
    try:
        stat = source.stat()  # before copying: a change during the copy is noticed next time
        shutil.copyfile(source, part)
        os.utime(part, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        os.replace(part, dest)
    except BaseException:
        _remove(part, dest.parent)
        raise


def _copy_cache_file(source: Path, dest: Path) -> None:
    """A rebuildable cache file, copied straight to its real name (its folder exists).
    The modified time is set last, so a copy cut short (app closed, drive pulled) has
    another size or time than the lead and the next sync copies it again."""
    with open(source, "rb") as src:
        stat = os.fstat(src.fileno())  # before reading: a change during the copy is noticed next time
        try:
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o666)
        except OSError as exc:
            if exc.errno != errno.ELOOP:
                raise
            fd = None
        if fd is not None and os.fstat(fd).st_nlink > 1:
            os.close(fd)
            fd = None
        if fd is None:
            _copy_file(source, dest)  # a link in its place is replaced, never written through
            return
        try:
            os.ftruncate(fd, 0)
            with open(fd, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
            os.utime(dest, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        except BaseException:
            _remove(dest, dest.parent)
            raise


def _copy_backup_files(source: Path, target: Path, to_copy: list[str], sizes: dict[str, tuple[int, float]]) -> None:
    """Copies the files of a sync, several at once. Stops soon after a cancel (each copy
    finishes its current file) and on the first error, which is then raised."""
    for folder in sorted({(target / rel).parent for rel in to_copy}):
        folder.mkdir(parents=True, exist_ok=True)  # once per folder, not per file
    pending = iter(sorted(to_copy))
    take = threading.Lock()
    errors: list[BaseException] = []

    def work() -> None:
        while not (_cancel.is_set() or errors):
            with take:
                rel = next(pending, None)
            if rel is None:
                return
            src, dest = source / rel, target / rel
            try:
                if Path(rel).parts[0] in _CACHE_FOLDERS:
                    _copy_cache_file(src, dest)
                else:
                    _copy_file(src, dest)
            except FileNotFoundError:
                if os.path.lexists(src):
                    errors.append(OSError(f"Couldn't write {dest}"))
                    return
                # else: removed from the lead since the comparison (e.g. a cache clean-up)
            except BaseException as exc:  # noqa: BLE001 - raised below, in the backup's own thread
                errors.append(exc)
                return
            with _progress_lock:
                _job.done_files += 1
                _job.done_bytes += sizes[rel][0]

    workers = [threading.Thread(target=work, daemon=True) for _ in range(max(1, min(BACKUP_WORKERS, len(to_copy))))]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    if errors:
        raise errors[0]
    _check_cancel()


def _copy_database(source: Path, dest: Path) -> None:
    """A consistent copy of the database (includes what is still in its write-ahead
    log), safe while the app keeps using it. Verified before it takes its real name."""
    if not source.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f".{dest.name}.part")
    _remove(part, dest.parent)
    try:
        src = sqlite3.connect(source)
        try:
            out = sqlite3.connect(part)
            try:
                src.backup(out)
                # Its own journal file only: a write-ahead log needs shared memory, which
                # network drives and cloud-synced folders don't offer for a first open.
                out.execute("PRAGMA journal_mode=DELETE")
                problems = out.execute("PRAGMA quick_check").fetchall()
                if problems != [("ok",)]:
                    raise StorageError(f"The copy of the database didn't pass its check: {problems[:3]}")
            finally:
                out.close()
        finally:
            src.close()
        os.replace(part, dest)
    except BaseException:
        _remove(part, dest.parent)
        raise


def _repoint_thumbnails(db_path: Path, old_dir: Path, new_dir: Path) -> None:
    """Photo rows remember where their thumbnail file is; after a move that is the new
    thumbnails folder."""
    if not db_path.exists():
        return
    old, new = str(old_dir).rstrip("/") + "/", str(new_dir).rstrip("/") + "/"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE photos SET thumbnail_path = ? || substr(thumbnail_path, ?) WHERE substr(thumbnail_path, 1, ?) = ?",
            (new, len(old) + 1, len(old), old),
        )
        conn.commit()
    finally:
        conn.close()


def _remove_empty_dirs(root: Path, keep_root: bool = False) -> None:
    for folder, _dirs, _files in os.walk(root, topdown=False):
        path = Path(folder)
        if path == root and keep_root:
            continue
        try:
            _remove(path / ".DS_Store", path)
            path.rmdir()  # only succeeds when empty
        except (OSError, ValueError):
            pass


def _busy_reason() -> str | None:
    """A running scan or check writes into the data folder for a long time."""
    from app import peoplelapse
    from app.scanner.blur_job import blur_controller
    from app.scanner.content_job import content_controller
    from app.scanner.edge_blur_job import edge_blur_controller
    from app.scanner.face_job import face_controller, regroup_controller
    from app.scanner.job_manager import scan_controller
    from app.scanner.rotation_job import rotation_controller

    running = [
        ("a scan", scan_controller), ("the rotation check", rotation_controller),
        ("the blur check", blur_controller), ("the blur check", edge_blur_controller),
        ("the face search", face_controller), ("matching faces", regroup_controller), ("content search", content_controller),
        ("People Lapse", peoplelapse.controller),
    ]
    for name, controller in running:
        if controller.is_running():
            return name
    return None


# --- Moving the database -----------------------------------------------------------------

def move_target(chosen: str | Path) -> Path:
    """The folder the data would live in: the chosen folder itself when it is empty (or
    new), otherwise a "Keepers" folder inside it."""
    folder = _resolved(chosen)
    if _is_empty(folder) or folder.name in (DATA_FOLDER_NAME, OLD_DATA_FOLDER_NAME):
        return folder
    return folder / DATA_FOLDER_NAME


def check_move(config: AppConfig, chosen: str | Path) -> dict:
    """What a move to `chosen` would do, and anything that stands in its way. Changes nothing."""
    source = _resolved(config.app_support_path)
    target = move_target(chosen)
    problems: list[str] = []
    notes: list[str] = []
    size = data_size(source)
    free = None
    if target == source:
        problems.append("The database is already in this folder.")
    elif _is_within(target, source) or _is_within(source, target):
        problems.append("The new folder can't be inside the current database folder, or contain it.")
    elif not _is_empty(target):
        problems.append(f"{target} already holds files. Choose an empty folder.")
    else:
        for root in config.source_directories:
            if _is_within(target, _resolved(root)):
                problems.append(f"{target} is inside your photo folder {root}; its thumbnails would be scanned as photos.")
                break
        if config.backup_dir and (_is_within(target, _resolved(config.backup_dir)) or _is_within(_resolved(config.backup_dir), target)):
            problems.append("That's where the backup lives. The database and its backup need separate folders.")
        parent = _nearest_existing(target)
        if not os.access(parent, os.W_OK):
            problems.append(f"Can't write to {parent}.")
        else:
            free = _free_bytes(target)
            if free < size * 1.02 + 50_000_000:
                problems.append("Not enough free space there.")
    busy = _busy_reason()
    if busy:
        problems.append(f"Wait for {busy} to finish first.")
    if legacy_previews(config):
        notes.append("The old preview cache isn't moved (it isn't used any more). Delete it first to free its space.")
    if not problems and _looks_remote(target):
        notes.append("On a network drive or in a cloud-synced folder the app gets slower, and a sync program "
                     "copying the database while the app writes to it can damage it. A backup location is the "
                     "safer way to keep a second copy there.")
    return {"target": str(target), "size_bytes": size, "free_bytes": free, "ok": not problems,
            "problems": problems, "notes": notes}


def _looks_remote(target: Path) -> bool:
    text = str(target)
    return text.startswith("/Volumes/") or any(
        part in text for part in ("CloudStorage", "Mobile Documents", "Dropbox", "OneDrive", "Google Drive", "iCloud"))


def start_move(config: AppConfig, chosen: str | Path) -> dict:
    report = check_move(config, chosen)
    if not report["ok"]:
        raise StorageError(" ".join(report["problems"]))
    target = Path(report["target"])
    _begin("move", target, config)
    threading.Thread(target=_run_move, args=(config, target), daemon=True).start()
    return job_status()


def _switch(config: AppConfig, new_dir: Path) -> None:
    """From here on the app works with the data in new_dir."""
    dispose_engine()
    write_data_location(home_dir(), new_dir)
    config.app_support_dir = str(new_dir)
    setup_logging(config.logs_dir)
    init_engine(config.db_path)


def _run_move(config: AppConfig, target: Path) -> None:
    source = _resolved(config.app_support_path)
    created: list[Path] = []
    switched = False
    try:
        files = _list_files(source)
        db_size = sum((source / n).stat().st_size for n in _DB_FILES if (source / n).exists())
        _job.total_bytes = sum(size for size, _ in files.values()) + db_size
        _job.phase = "Copying"
        target.mkdir(parents=True, exist_ok=True)
        for rel, (size, _mtime) in sorted(files.items()):
            _check_cancel()
            _copy_file(source / rel, target / rel)
            created.append(target / rel)
            _job.done_bytes += size

        _check_cancel()
        _job.phase = "Copying the database"
        dispose_engine()  # nothing writes any more: the gate turns every request away
        _copy_database(source / DB_FILENAME, target / DB_FILENAME)
        created.append(target / DB_FILENAME)
        _repoint_thumbnails(target / DB_FILENAME, source / "thumbnails", target / "thumbnails")
        _job.done_bytes = _job.total_bytes

        _job.phase = "Checking the copy"
        for rel, (size, _mtime) in files.items():
            copied = target / rel
            if not copied.exists() or copied.stat().st_size != size:
                raise StorageError(f"The copy of {rel} is incomplete; nothing was changed.")
        _check_cancel()

        _job.phase = "Switching over"
        _switch(config, target)
        switched = True
        config.save()

        _job.phase = "Removing the old copy"
        leftovers = _remove_old_copy(source, files)
        logger.info("Database moved from %s to %s", source, target)
        _job.message = f"The database now lives in {target}."
        if leftovers:
            _job.message += f" {leftovers} files couldn't be removed from {source}; you can delete that folder yourself."
        _job.state = "done"
    except BaseException as exc:  # noqa: BLE001 - reported to the user; the old place stays in use
        if not switched:
            _undo_partial_copy(target, created)
            try:
                write_data_location(home_dir(), source)
                config.app_support_dir = str(source)
                setup_logging(config.logs_dir)
                init_engine(config.db_path)
            except Exception:  # noqa: BLE001
                logger.exception("Couldn't reopen the database after a failed move")
        if isinstance(exc, _Cancelled):
            _job.state, _job.message = "cancelled", "Move cancelled. Nothing was changed."
        elif switched:
            logger.exception("The database was moved, but cleaning up failed")
            _job.state, _job.message = "done", f"The database now lives in {target}. The old folder {source} couldn't be removed completely."
        else:
            logger.exception("Moving the database failed")
            _job.state = "failed"
            _job.error = str(exc) if isinstance(exc, (StorageError, OSError)) else f"Unexpected error: {exc}"
            _job.message = "The move failed. The database is still where it was."


def _undo_partial_copy(target: Path, created: list[Path]) -> None:
    for path in created + [target / f".{DB_FILENAME}.part"]:
        try:
            _remove(path, target)
        except (OSError, ValueError):
            pass
    if target.exists():
        _remove_empty_dirs(target)


def _remove_old_copy(source: Path, files: dict[str, tuple[int, float]]) -> int:
    """Removes exactly the files that were copied (plus the old database files), then
    the folders left empty. Returns how many couldn't be removed."""
    failed = 0
    for rel in list(files) + sorted(_DB_FILES):
        try:
            _remove(source / rel, source)
        except (OSError, ValueError):
            failed += 1
    # The default folder stays (it holds the pointer to the new place); others go when empty.
    _remove_empty_dirs(source, keep_root=source == _resolved(home_dir()))
    return failed


# --- Backup location ---------------------------------------------------------------------

def backup_target(chosen: str | Path) -> Path:
    """The folder the backup would live in: the chosen folder when it already is a
    backup of this app or is empty, otherwise a "Keepers Backup" folder inside it."""
    folder = _resolved(chosen)
    if (_marker_path(folder).exists() or _is_empty(folder)
            or folder.name in (BACKUP_FOLDER_NAME, OLD_BACKUP_FOLDER_NAME)):
        return folder
    return folder / BACKUP_FOLDER_NAME


def _marker_path(folder: Path) -> Path:
    """The backup's marker; a backup made under the app's earlier name has the old one."""
    marker = folder / BACKUP_MARKER
    old = folder / OLD_BACKUP_MARKER
    return old if not marker.exists() and old.exists() else marker


def _read_marker(folder: Path) -> dict | None:
    try:
        with open(_marker_path(folder)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def check_backup(config: AppConfig, chosen: str | Path) -> dict:
    source = _resolved(config.app_support_path)
    target = backup_target(chosen)
    problems: list[str] = []
    notes: list[str] = []
    marker = _read_marker(target)
    size = data_size(source)
    free = None
    if _is_within(target, source) or _is_within(source, target):
        problems.append("The backup can't be inside the database folder, or contain it.")
    elif marker is None and not _is_empty(target):
        problems.append(f"{target} already holds other files. Choose an empty folder.")
    else:
        for root in config.source_directories:
            if _is_within(target, _resolved(root)):
                problems.append(f"{target} is inside your photo folder {root}; its thumbnails would be scanned as photos.")
                break
        parent = _nearest_existing(target)
        if not os.access(parent, os.W_OK):
            problems.append(f"Can't write to {parent}.")
        else:
            free = _free_bytes(target)
            if marker is None and free < size * 1.02 + 50_000_000:
                problems.append("Not enough free space there.")
    if marker is not None and not problems:
        notes.append(f"This folder already holds a backup (last brought up to date {marker.get('last_sync', 'at an unknown time')}). "
                     "The next sync makes it match the current database.")
    return {"target": str(target), "size_bytes": size, "free_bytes": free, "ok": not problems,
            "problems": problems, "notes": notes}


def set_backup(config: AppConfig, chosen: str | Path | None, auto: bool = True) -> None:
    """Choose (or, with None, remove) the backup location. Removing it only forgets the
    location: the backup's files stay where they are."""
    if chosen is None:
        config.backup_dir, config.backup_auto, config.backup_last_sync = "", False, ""
        config.save()
        return
    report = check_backup(config, chosen)
    if not report["ok"]:
        raise StorageError(" ".join(report["problems"]))
    target = Path(report["target"])
    marker = _read_marker(target)
    config.backup_dir = str(target)
    config.backup_auto = auto
    config.backup_last_sync = (marker or {}).get("last_sync", "")
    config.save()


def backup_connected(config: AppConfig) -> bool:
    """Whether the backup's drive is there: its folder exists, or (before the first
    sync) the folder it will be created in does."""
    if not config.backup_dir:
        return False
    target = Path(config.backup_dir)
    return target.is_dir() or (target.parent.is_dir() and not str(target.parent) == "/Volumes")


def start_backup(config: AppConfig) -> dict:
    if not config.backup_dir:
        raise StorageError("No backup location is set.")
    if not backup_connected(config):
        raise StorageError(f"The backup location isn't connected: {config.backup_dir}")
    target = Path(config.backup_dir)
    _begin("backup", target, config)
    threading.Thread(target=_run_backup, args=(config, target), daemon=True).start()
    return job_status()


def _write_marker(target: Path, data: dict) -> None:
    tmp = target / f"{BACKUP_MARKER}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, target / BACKUP_MARKER)


def _run_backup(config: AppConfig, target: Path) -> None:
    source = _resolved(config.app_support_path)
    try:
        if not (source / DB_FILENAME).exists():
            raise StorageError("The database isn't where it should be; the backup was left untouched.")
        marker = _read_marker(target)
        if marker is not None and _marker_path(target).name == OLD_BACKUP_MARKER:
            # A backup from the app's earlier name: it gets the new marker, and the sync
            # below replaces its old database file with the new one.
            os.replace(target / OLD_BACKUP_MARKER, target / BACKUP_MARKER)
        if marker is None:
            if not _is_empty(target):
                raise StorageError(f"{target} holds files that aren't a backup of this app; nothing was written.")
            target.mkdir(parents=True, exist_ok=True)
            _write_marker(target, {"source": str(source), "last_sync": ""})

        _job.phase = "Comparing"
        lead = _list_files(source)
        mirror = _list_files(target)
        to_copy = [
            rel for rel, (size, mtime) in lead.items()
            if rel not in mirror or mirror[rel][0] != size or abs(mirror[rel][1] - mtime) > _MTIME_SLACK_S
        ]
        to_remove = [rel for rel in mirror if rel not in lead]
        db_size = (source / DB_FILENAME).stat().st_size
        copy_bytes = sum(lead[rel][0] for rel in to_copy)
        _job.total_bytes = copy_bytes + db_size
        _job.total_files = len(to_copy) + 1  # + the database
        if _free_bytes(target) < copy_bytes + db_size + 50_000_000:
            raise StorageError("Not enough free space at the backup location.")

        _job.phase = "Copying"
        _job.copy_started = time.monotonic()
        _check_cancel()
        _copy_backup_files(source, target, to_copy, lead)

        _job.phase = "Copying the database"
        _copy_database(source / DB_FILENAME, target / DB_FILENAME)
        _job.done_bytes, _job.done_files = _job.total_bytes, _job.total_files
        _job.copy_started = 0.0

        _job.phase = "Removing what is gone"
        for rel in to_remove:
            _check_cancel()
            try:
                _remove(target / rel, target)
            except (OSError, ValueError):
                pass
        _remove_empty_dirs(target, keep_root=True)

        now = datetime.datetime.now().isoformat(timespec="seconds")
        _write_marker(target, {"source": str(source), "last_sync": now, "files": len(lead) + 1,
                               "bytes": sum(size for size, _ in lead.values()) + db_size})
        config.backup_last_sync = now
        config.save()
        logger.info("Backup brought up to date in %s: %s files copied, %s removed", target, len(to_copy), len(to_remove))
        _job.message = (f"Backup is up to date: {len(to_copy):,} files copied, {len(to_remove):,} removed."
                        if to_copy or to_remove else "Backup is up to date. Only the database had changed.")
        _job.state = "done"
    except _Cancelled:
        _job.state, _job.message = "cancelled", "Backup stopped. The next sync continues where this one left off."
    except BaseException as exc:  # noqa: BLE001 - reported to the user
        logger.exception("Backup failed")
        _job.state = "failed"
        _job.error = str(exc) if isinstance(exc, (StorageError, OSError)) else f"Unexpected error: {exc}"
        _job.message = "The backup failed."


def auto_backup_due(config: AppConfig, now: datetime.datetime | None = None) -> bool:
    if not (config.backup_dir and config.backup_auto) or is_running() or _busy_reason():
        return False
    if not backup_connected(config):
        return False
    if not config.backup_last_sync:
        return True
    try:
        last = datetime.datetime.fromisoformat(config.backup_last_sync)
    except ValueError:
        return True
    return (now or datetime.datetime.now()) - last >= AUTO_BACKUP_EVERY


def start_auto_backup(get_config, interval_s: float = 600.0) -> threading.Event:
    """Looks every few minutes whether the daily backup is due (and its drive is
    connected). Set the returned event to stop."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval_s):
            try:
                config = get_config()
                if config is not None and auto_backup_due(config):
                    start_backup(config)
            except Exception:  # noqa: BLE001 - tried again at the next look
                logger.exception("Automatic backup couldn't start")

    threading.Thread(target=loop, daemon=True).start()
    return stop
