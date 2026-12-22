"""The two pretrained models behind face search: where they live and how they get there.

- YuNet finds faces (box, five landmarks, score). OpenCV Zoo, MIT licence.
- SFace describes a found face as 128 numbers; faces of the same person get similar
  numbers. OpenCV Zoo, Apache-2.0.

Both run in OpenCV (cv2.FaceDetectorYN / cv2.FaceRecognizerSF), no extra library. They
sit in the app's data folder next to the rotation model. Like app/rotation_model.py,
the only network access is download(), called only when the user clicks to set face
search up, and each file is checked against a fixed size and SHA-256 fingerprint.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import shutil
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from app.config import AppConfig

logger = logging.getLogger("keepers.app")


@dataclass(frozen=True)
class ModelFile:
    filename: str
    sha256: str
    size: int
    url: str


_ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
DETECTOR = ModelFile(
    "face_detection_yunet_2023mar.onnx",
    "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    232_589,
    f"{_ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
)
RECOGNIZER = ModelFile(
    "face_recognition_sface_2021dec.onnx",
    "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    38_696_353,
    f"{_ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
)
MODELS = (DETECTOR, RECOGNIZER)
SOURCE = "YuNet (MIT) and SFace (Apache-2.0) from the OpenCV model zoo (github.com/opencv/opencv_zoo)"
# Written when the models are installed: photos scanned from then on get their faces
# found automatically; older ones only when the user asks for the whole library.
STATE_FILE = "faces_state.json"


def path_of(config: AppConfig, model: ModelFile) -> Path:
    return config.models_dir / model.filename


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_verified: dict[tuple[str, float, int], bool] = {}  # (path, mtime, size) -> fingerprint ok


def _valid(path: Path, model: ModelFile) -> bool:
    if not path.exists():
        return False
    stat = path.stat()
    key = (str(path), stat.st_mtime, stat.st_size)
    if key not in _verified:
        _verified[key] = stat.st_size == model.size and _sha256(path) == model.sha256
    return _verified[key]


def status(config: AppConfig) -> dict:
    valid = all(_valid(path_of(config, m), m) for m in MODELS)
    return {
        "installed": all(path_of(config, m).exists() for m in MODELS),
        "valid": valid,
        "path": str(config.models_dir),
        "size": sum(m.size for m in MODELS),
        "source": SOURCE,
        "enabled_at": enabled_at(config),
    }


def is_ready(config: AppConfig) -> bool:
    return all(_valid(path_of(config, m), m) for m in MODELS)


def enabled_at(config: AppConfig) -> str | None:
    """When face search was set up (ISO, naive UTC like the database's timestamps)."""
    try:
        return json.loads((config.models_dir / STATE_FILE).read_text()).get("enabled_at")
    except (FileNotFoundError, ValueError):
        return None


def _mark_enabled(config: AppConfig) -> None:
    if enabled_at(config) is None:
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        (config.models_dir / STATE_FILE).write_text(json.dumps({"enabled_at": now.isoformat(timespec="seconds")}))


def _install(config: AppConfig, model: ModelFile, temp: Path) -> None:
    """Move a downloaded/copied file into place -- only if it is exactly the model."""
    if temp.stat().st_size != model.size or _sha256(temp) != model.sha256:
        # The rejected .part file stays (the next download overwrites it); deleting files
        # is reserved for app/safe_file_operations.py.
        raise ValueError(f"{model.filename} doesn't match its expected fingerprint; it was not installed.")
    temp.replace(path_of(config, model))


def install_from_files(config: AppConfig, sources: dict[str, Path]) -> None:
    """Use copies of the models already on this Mac (no network), by filename."""
    config.models_dir.mkdir(parents=True, exist_ok=True)
    for model in MODELS:
        if _valid(path_of(config, model), model):
            continue
        temp = config.models_dir / (model.filename + ".part")
        shutil.copyfile(sources[model.filename], temp)
        _install(config, model, temp)
    _mark_enabled(config)


def download(config: AppConfig, progress=lambda done, total: None) -> None:
    """Fetch both models once (39 MB). Called only on the user's explicit request;
    progress(bytes done, bytes total) as it goes."""
    config.models_dir.mkdir(parents=True, exist_ok=True)
    total = sum(m.size for m in MODELS)
    done = sum(m.size for m in MODELS if _valid(path_of(config, m), m))
    for model in MODELS:
        if _valid(path_of(config, model), model):
            continue
        temp = config.models_dir / (model.filename + ".part")
        logger.info("Downloading face model from %s", model.url)
        with urllib.request.urlopen(model.url, timeout=60) as response, open(temp, "wb") as out:
            for chunk in iter(lambda: response.read(1 << 20), b""):
                out.write(chunk)
                done += len(chunk)
                progress(done, total)
        _install(config, model, temp)
    _mark_enabled(config)
    logger.info("Face models installed in %s", config.models_dir)
