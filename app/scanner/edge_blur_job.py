"""Background job: the edge blur measure (quality_technical.compute_edge_blur) for an
event's photos scanned before it existed. New scans measure it themselves.

No model and no verdicts are involved, so it works right after cataloguing. Resumable
(results are stored as they come in), and like all of app/scanner it only writes database
fields; it never touches a photo.
"""

from __future__ import annotations

import datetime
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from PIL import Image
from sqlalchemy import select

from app.config import AppConfig
from app.db.crud import directory_within, photo_in_library
from app.db.models import Photo, QualityAnalysis
from app.db.session import session_scope
from app.scanner.image_io import open_image_reduced
from app.scanner.quality_technical import EDGE_BLUR_VERSION, compute_edge_blur

logger = logging.getLogger("keepers.app")

THREADS = 4  # decoding and OpenCV release the GIL; more mostly queues on the drive
WRITE_BATCH = 100
_READ_EDGE = 1024  # what the measure works at; a JPEG decodes much faster at this size


class EdgeBlurController:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict = {"state": "IDLE"}

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        return dict(self._status)

    def start(self, config: AppConfig, scope_roots: list[str], folder: str) -> None:
        with self._lock:
            if self.is_running():
                raise RuntimeError("Edges are already being measured")
            self._status = {"state": "RUNNING", "phase": "Measuring edges", "processed": 0, "total": 0}
            self._thread = threading.Thread(target=self._run, args=(config, scope_roots, folder), daemon=True)
            self._thread.start()

    def _progress(self, phase: str, processed: int, total: int) -> None:
        self._status.update(phase=phase, processed=processed, total=total)

    def _run(self, config: AppConfig, scope_roots: list[str], folder: str) -> None:
        try:
            self._status = {"state": "DONE", **measure_folder(config, scope_roots, folder, self._progress)}
        except Exception as exc:  # noqa: BLE001 - reported in the UI, never crashes the app
            logger.exception("Measuring edges failed")
            self._status = {"state": "ERROR", "message": str(exc)}


edge_blur_controller = EdgeBlurController()


def _measure_one(config: AppConfig, sha: str, path: str) -> tuple[bool, float | None, float | None]:
    """(readable, blur, shake), from the original."""
    try:
        return (True, *compute_edge_blur(open_image_reduced(path, _READ_EDGE)))
    except Exception as exc:  # noqa: BLE001 - unreadable now (drive gone, corrupt): try again next time
        logger.info("Couldn't measure edges of %s: %s", path, exc)
        return False, None, None


def measure_folder(config: AppConfig, scope_roots: list[str] | None, folder: str,
                   progress=lambda phase, done, total: None) -> dict:
    """Measures the folder's photos that don't have the current version yet. Exact copies
    are read once."""
    with session_scope() as session:
        rows = session.execute(
            select(Photo.id, Photo.sha256, Photo.path).join(QualityAnalysis).where(
                Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None),
                photo_in_library(scope_roots), directory_within(folder),
                QualityAnalysis.edge_blur_version.is_(None) | (QualityAnalysis.edge_blur_version != EDGE_BLUR_VERSION),
            )
        ).all()
    ids_by_sha: dict[str, list[int]] = {}
    path_of: dict[str, str] = {}
    for photo_id, sha, path in rows:
        ids_by_sha.setdefault(sha, []).append(photo_id)
        path_of.setdefault(sha, path)
    todo = list(path_of.items())
    measured = 0
    with ThreadPoolExecutor(THREADS) as pool:
        for start in range(0, len(todo), WRITE_BATCH):
            batch = todo[start:start + WRITE_BATCH]
            results = list(pool.map(lambda item: _measure_one(config, *item), batch))
            with session_scope() as session:
                for (sha, _path), (readable, blur, shake) in zip(batch, results):
                    if not readable:
                        continue
                    measured += 1
                    for photo_id in ids_by_sha[sha]:
                        qa = session.get(QualityAnalysis, photo_id)
                        if qa is not None:
                            qa.edge_blur_px, qa.edge_shake_px, qa.edge_blur_version = blur, shake, EDGE_BLUR_VERSION
            progress("Measuring edges", min(start + WRITE_BATCH, len(todo)), len(todo))
    return {"measured": measured, "unreadable": len(todo) - measured,
            "finished_at": datetime.datetime.now().isoformat(timespec="seconds")}
