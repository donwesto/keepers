"""The pretrained image model behind rotation checking: where it lives and how it gets there.

It sits in the app's data folder (~/Library/Application Support/Keepers/models),
next to the database and thumbnails -- not in the code repository. Everything runs
offline. The only network access in this module is download(), and the app calls it
only when the user clicks "Download"; the file is checked against a fixed SHA-256
fingerprint before it is used.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import urllib.request
from pathlib import Path

from app.config import AppConfig

logger = logging.getLogger("keepers.app")

MODEL_FILENAME = "mobilenetv2-12.onnx"
MODEL_SHA256 = "c0c3f76d93fa3fd6580652a45618618a220fced18babf65774ed169de0432ad5"
MODEL_SIZE = 13_964_571
# ONNX Model Zoo (github.com/onnx/models), MobileNetV2 trained on ImageNet, Apache-2.0.
MODEL_URL = "https://github.com/onnx/models/raw/main/validated/vision/classification/mobilenet/model/mobilenetv2-12.onnx"
MODEL_SOURCE = "MobileNetV2 from the ONNX Model Zoo (github.com/onnx/models), Apache-2.0"


def model_path(config: AppConfig) -> Path:
    return config.models_dir / MODEL_FILENAME


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_verified: dict[tuple[str, float, int], bool] = {}  # (path, mtime, size) -> fingerprint ok


def _valid(path: Path) -> bool:
    stat = path.stat()
    key = (str(path), stat.st_mtime, stat.st_size)
    if key not in _verified:
        _verified[key] = stat.st_size == MODEL_SIZE and _sha256(path) == MODEL_SHA256
    return _verified[key]


def status(config: AppConfig) -> dict:
    path = model_path(config)
    if not path.exists():
        return {"installed": False, "valid": False, "path": str(path), "size": MODEL_SIZE, "source": MODEL_SOURCE}
    valid = _valid(path)
    return {"installed": True, "valid": valid, "path": str(path), "size": MODEL_SIZE, "source": MODEL_SOURCE}


def is_ready(config: AppConfig) -> bool:
    return status(config)["valid"]


def _install(config: AppConfig, temp: Path) -> None:
    """Move a downloaded/copied file into place -- only if it is exactly the model."""
    if _sha256(temp) != MODEL_SHA256:
        # The rejected .part file stays (the next download overwrites it); deleting files
        # is reserved for app/safe_file_operations.py.
        raise ValueError("The model file doesn't match its expected fingerprint; it was not installed.")
    temp.replace(model_path(config))


def install_from_file(config: AppConfig, source: Path) -> None:
    """Use a copy of the model that is already on this Mac (no network)."""
    config.models_dir.mkdir(parents=True, exist_ok=True)
    temp = config.models_dir / (MODEL_FILENAME + ".part")
    shutil.copyfile(source, temp)
    _install(config, temp)


def download(config: AppConfig, url: str = MODEL_URL, progress=lambda done, total: None) -> None:
    """Fetch the model once (14 MB). Called only on the user's explicit request;
    progress(bytes done, bytes total) as it goes."""
    config.models_dir.mkdir(parents=True, exist_ok=True)
    temp = config.models_dir / (MODEL_FILENAME + ".part")
    logger.info("Downloading rotation model from %s", url)
    done = 0
    with urllib.request.urlopen(url, timeout=60) as response, open(temp, "wb") as out:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            out.write(chunk)
            done += len(chunk)
            progress(done, MODEL_SIZE)
    _install(config, temp)
    logger.info("Rotation model installed at %s", model_path(config))
