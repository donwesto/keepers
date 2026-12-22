"""The pretrained model that outlines people, for stills from video (app/video_still.py).

PP-HumanSeg from the OpenCV model zoo (Apache-2.0, 6 MB): for each pixel of a picture,
whether it shows a person. Frames are compared with each other to find what passes
through a clip, but someone who walks along with the camera stays at the same spot in
most frames and looks like background that way; the outlines tell them apart.

It runs in OpenCV (cv2.dnn), no extra library, and sits in the app's data folder next to
the other models. Like app/face_models.py, the only network access is download(), called
only when the user clicks to set it up, and the file is checked against a fixed size and
SHA-256 fingerprint before it is used.
"""

from __future__ import annotations

import logging
import shutil
import threading
from pathlib import Path

import cv2
import numpy as np

from app import model_switches
from app.config import AppConfig
from app.face_models import ModelFile, _sha256

logger = logging.getLogger("keepers.app")

MODEL = ModelFile(
    "human_segmentation_pphumanseg_2023mar.onnx",
    "552d8a984054e59b5d773d24b9b12022b22046ceb2bbc4c9aaeaceb36a9ddf24",
    6_163_938,
    "https://github.com/opencv/opencv_zoo/raw/main/models/human_segmentation_pphumanseg/"
    "human_segmentation_pphumanseg_2023mar.onnx",
)
SOURCE = "PP-HumanSeg (Apache-2.0) from the OpenCV model zoo (github.com/opencv/opencv_zoo)"
INPUT_SIZE = 192    # the model looks at a picture squeezed to 192 x 192
PERSON = 0.5        # probability from which a pixel counts as a person


def path_of(config: AppConfig) -> Path:
    return config.models_dir / MODEL.filename


_verified: dict[tuple[str, float, int], bool] = {}  # (path, mtime, size) -> fingerprint ok


def is_ready(config: AppConfig) -> bool:
    path = path_of(config)
    if not path.exists():
        return False
    stat = path.stat()
    key = (str(path), stat.st_mtime, stat.st_size)
    if key not in _verified:
        _verified[key] = stat.st_size == MODEL.size and _sha256(path) == MODEL.sha256
    return _verified[key]


def status(config: AppConfig) -> dict:
    return {"ready": is_ready(config), "size": MODEL.size, "source": SOURCE}


def _install(config: AppConfig, temp: Path) -> None:
    """Move a downloaded/copied file into place -- only if it is exactly the model."""
    if temp.stat().st_size != MODEL.size or _sha256(temp) != MODEL.sha256:
        # The rejected .part file stays (the next download overwrites it); deleting files
        # is reserved for app/safe_file_operations.py.
        raise ValueError(f"{MODEL.filename} doesn't match its expected fingerprint; it was not installed.")
    temp.replace(path_of(config))


def install_from_file(config: AppConfig, source: Path) -> None:
    """Use a copy of the model already on this Mac (no network)."""
    config.models_dir.mkdir(parents=True, exist_ok=True)
    if is_ready(config):
        return
    temp = config.models_dir / (MODEL.filename + ".part")
    shutil.copyfile(source, temp)
    _install(config, temp)


def download(config: AppConfig, progress=lambda done, total: None) -> None:
    """Fetch the model once (6 MB). Called only on the user's explicit request;
    progress(bytes done, bytes total) as it goes."""
    import urllib.request

    config.models_dir.mkdir(parents=True, exist_ok=True)
    if is_ready(config):
        return
    temp = config.models_dir / (MODEL.filename + ".part")
    logger.info("Downloading the people model from %s", MODEL.url)
    done = 0
    with urllib.request.urlopen(MODEL.url, timeout=60) as response, open(temp, "wb") as out:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            out.write(chunk)
            done += len(chunk)
            progress(done, MODEL.size)
    _install(config, temp)
    logger.info("People model installed in %s", config.models_dir)


_net_lock = threading.Lock()
_net: tuple[str, cv2.dnn.Net] | None = None


def _network(path: Path) -> cv2.dnn.Net:
    global _net
    if _net is None or _net[0] != str(path):
        _net = (str(path), cv2.dnn.readNet(str(path)))
    return _net[1]


def outline(path: Path, frames_bgr: list[np.ndarray]) -> list[np.ndarray]:
    """Per frame, where it shows a person (bool, the frame's size)."""
    masks = []
    with _net_lock:
        net = _network(path)
        for frame in frames_bgr:
            h, w = frame.shape[:2]
            rgb = cv2.cvtColor(cv2.resize(frame, (INPUT_SIZE, INPUT_SIZE), interpolation=cv2.INTER_AREA),
                               cv2.COLOR_BGR2RGB)
            blob = ((rgb.astype(np.float32) / 255.0 - 0.5) / 0.5).transpose(2, 0, 1)[None]
            net.setInput(blob)
            scores = net.forward()[0].astype(np.float32)          # (2, 192, 192): background, person
            scores -= scores.max(axis=0, keepdims=True)
            person = np.exp(scores[1]) / np.exp(scores).sum(axis=0)
            masks.append(cv2.resize(person, (w, h), interpolation=cv2.INTER_LINEAR) > PERSON)
    return masks


def outliner(config: AppConfig):
    """outline() for this app's model, or None while it isn't set up or is turned off."""
    if not model_switches.enabled(config, "people") or not is_ready(config):
        return None
    path = path_of(config)
    return lambda frames: outline(path, frames)
