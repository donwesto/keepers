"""The first-run setup screen (/setup): the optional model downloads it offers.

Choosing where the data lives is the move in app/storage.py, and adding a photo folder
is the library's own source-folder API; this module only runs the downloads the user
ticked, one after another in the background, with progress. Each download is the
model module's own download() (the same one the library's buttons use), so every file
is still checked against its fixed size and SHA-256 fingerprint before it is used.
Nothing is downloaded that the user did not tick.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Callable

from app import content_models, face_models, people_model, rotation_model
from app.config import AppConfig

logger = logging.getLogger("keepers.app")


@dataclass(frozen=True)
class Feature:
    key: str
    title: str
    blurb: str
    later: str  # where it can still be set up after skipping it here
    size: Callable[[], int]
    is_ready: Callable[[AppConfig], bool]
    source: str


FEATURES = (
    Feature(
        "rotation", "Rotation detection",
        "Finds photos that are sideways or upside down, so you can turn them with one click.",
        "Tools → Check rotation",
        lambda: rotation_model.MODEL_SIZE, lambda c: rotation_model.is_ready(c), rotation_model.MODEL_SOURCE,
    ),
    Feature(
        "faces", "Face recognition",
        "Finds the faces in your photos and groups them by person, so you can name people and find their photos.",
        "Set up face search… in the library's sidebar",
        lambda: sum(m.size for m in face_models.MODELS), lambda c: face_models.is_ready(c), face_models.SOURCE,
    ),
    Feature(
        "content", "Search by what photos show",
        "Lets you search for things like “bike” or “beach” (in English, German and more), not only names and dates.",
        "the Content button next to the search field",
        content_models.total_size, lambda c: content_models.is_ready(c), content_models.SOURCE,
    ),
    Feature(
        "people", "People in video stills",
        "When you make a still from a video, also removes people who walk along with the camera.",
        "the Ghost Town page (right-click a video)",
        lambda: people_model.MODEL.size, lambda c: people_model.is_ready(c), people_model.SOURCE,
    ),
)
BY_KEY = {f.key: f for f in FEATURES}


def features(config: AppConfig) -> list[dict]:
    return [{"key": f.key, "title": f.title, "blurb": f.blurb, "later": f.later, "size": f.size(),
             "source": f.source, "ready": f.is_ready(config)} for f in FEATURES]


def _download(key: str, config: AppConfig, progress) -> None:
    if key == "rotation":
        rotation_model.download(config, progress=progress)
    elif key == "faces":
        face_models.download(config, progress=progress)
    elif key == "people":
        people_model.download(config, progress=progress)
    else:
        content_models.download(config, progress)


class ModelDownloads:
    """The downloads ticked on the setup screen: one at a time, one job at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict = {"state": "idle", "items": []}

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        with self._lock:
            return {**self._status, "items": [dict(item) for item in self._status["items"]]}

    def start(self, config: AppConfig, keys: list[str], after_content: Callable[[], None] | None = None) -> dict:
        """keys: the features the user ticked. Those already installed are skipped.
        after_content: called once the content search models are in (to describe the
        library's photos, as the library's own Content button does)."""
        unknown = [k for k in keys if k not in BY_KEY]
        if unknown:
            raise ValueError(f"Unknown model: {', '.join(unknown)}")
        with self._lock:
            if self.is_running():
                raise RuntimeError("The models are already being downloaded.")
            wanted = [BY_KEY[k] for k in dict.fromkeys(keys) if not BY_KEY[k].is_ready(config)]
            items = [{"key": f.key, "title": f.title, "state": "waiting", "done_bytes": 0, "total_bytes": f.size(),
                      "error": ""} for f in wanted]
            self._status = {"state": "running" if items else "done", "items": items}
            if items:
                self._thread = threading.Thread(target=self._run, args=(config, after_content), daemon=True)
                self._thread.start()
        return self.status()

    def _run(self, config: AppConfig, after_content) -> None:
        failed = False
        for item in self._status["items"]:
            key = item["key"]

            def progress(done: int, total: int, item=item) -> None:
                item["done_bytes"], item["total_bytes"] = done, total

            item["state"] = "downloading"
            try:
                _download(key, config, progress)
            except Exception as exc:  # noqa: BLE001 - network or fingerprint problem, shown to the user
                logger.exception("Setup: downloading the %s model failed", key)
                item["state"], item["error"] = "failed", str(exc) or exc.__class__.__name__
                failed = True
                continue
            item["state"], item["done_bytes"] = "done", item["total_bytes"]
            if key == "content" and after_content is not None:
                try:
                    after_content()
                except Exception:  # noqa: BLE001 - the library's Content button can still do it
                    logger.exception("Setup: describing the library for content search couldn't start")
        with self._lock:
            self._status["state"] = "failed" if failed else "done"


downloads = ModelDownloads()
