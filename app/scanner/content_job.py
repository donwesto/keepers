"""Background job: describe every library photo for content search.

Runs once the user set content search up (first downloading the models, with
progress), after every scan, and on request. For each picture without a vector yet it
reads the cached 512 px thumbnail -- never the photo drive -- and stores its vector
(app/scanner/clip_model.py) per content hash. Resumable: vectors are stored as they
come. About 30 ms per photo.

Like all of app/scanner it only writes its own cache files; it never touches a photo.
It waits for a running rotation check, blur check or face search instead of competing
with them.
"""

from __future__ import annotations

import datetime
import logging
import threading
import time

from PIL import Image
from sqlalchemy import select

from app import content_models as cm
from app import model_switches
from app.config import AppConfig
from app.content_search import content_index
from app.db.crud import photo_in_library
from app.db.models import Photo
from app.db.session import session_scope
from app.scanner import clip_model
from app.scanner.blur_job import blur_controller
from app.scanner.face_job import face_controller
from app.scanner.rotation_job import rotation_controller
from app.scanner.thumbnails import thumbnail_path_for

logger = logging.getLogger("keepers.app")

BATCH = 32


class ContentController:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict = {"state": "IDLE"}

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        return dict(self._status)

    def start(self, config: AppConfig, scope_roots: list[str], download: bool = False) -> None:
        """download: fetch the models first (the user agreed to it)."""
        with self._lock:
            if self.is_running():
                raise RuntimeError("Content search is already being prepared")
            model_switches.require(config, "content")
            if not download and not cm.is_ready(config):
                raise RuntimeError("The content search models aren't installed yet")
            self._status = {"state": "RUNNING", "phase": "Preparing", "processed": 0, "total": 0}
            self._thread = threading.Thread(target=self._run, args=(config, scope_roots, download), daemon=True)
            self._thread.start()

    def _progress(self, phase: str, processed: int, total: int) -> None:
        self._status.update(phase=phase, processed=processed, total=total)

    def _run(self, config: AppConfig, scope_roots: list[str], download: bool) -> None:
        try:
            if download and not cm.is_ready(config):
                cm.download(config, lambda done, total: self._progress("Downloading the models", done, total))
            summary = run_content_indexing(config, scope_roots, progress=self._progress)
            self._status = {"state": "DONE", **summary}
        except Exception as exc:  # noqa: BLE001 - reported in the UI, never crashes the app
            logger.exception("Content search indexing failed")
            self._status = {"state": "ERROR", "message": str(exc)}


content_controller = ContentController()


def library_shas(scope_roots: list[str] | None) -> list[str]:
    with session_scope() as session:
        return list(session.execute(
            select(Photo.sha256).where(Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None),
                                       photo_in_library(scope_roots)).distinct()
        ).scalars())


def missing(config: AppConfig, scope_roots: list[str] | None) -> list[str]:
    """Library pictures with a thumbnail but no vector yet."""
    return [s for s in library_shas(scope_roots)
            if not clip_model.embedding_path(config.content_embeddings_dir, s).exists()
            and thumbnail_path_for(config.thumbnails_dir, s).exists()]


def run_content_indexing(config: AppConfig, scope_roots: list[str] | None,
                         progress=lambda phase, done, total: None) -> dict:
    while rotation_controller.is_running() or blur_controller.is_running() or face_controller.is_running():
        progress("Waiting for the other checks", 0, 0)
        time.sleep(2)
    todo = missing(config, scope_roots)
    encoder = clip_model.shared(clip_model.ImageEncoder, str(cm.path_of(config, cm.IMAGE))) if todo else None
    described = 0
    for start in range(0, len(todo), BATCH):
        batch, images = [], []
        for sha in todo[start:start + BATCH]:
            try:
                with Image.open(thumbnail_path_for(config.thumbnails_dir, sha)) as opened:
                    images.append(opened.convert("RGB"))
                batch.append(sha)
            except Exception as exc:  # noqa: BLE001 - an unreadable thumbnail is tried again next time
                logger.info("Couldn't read the thumbnail of %s: %s", sha, exc)
        if batch:
            for sha, vector in zip(batch, encoder.embed(images)):
                clip_model.save_embedding(config.content_embeddings_dir, sha, vector)
                content_index.add(sha, vector)
            described += len(batch)
        progress("Describing photos", min(start + BATCH, len(todo)), len(todo))
    return {
        "described": described,
        "finished_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
