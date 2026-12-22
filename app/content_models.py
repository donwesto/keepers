"""The pretrained models behind searching photos by what they show ("bike", "Fahrrad").

A CLIP-type pair that puts pictures and words into the same 512-number space:
- the image side: OpenAI CLIP ViT-B/32 (MIT), ONNX export by Xenova;
- the text side: sentence-transformers clip-ViT-B-32-multilingual-v1 (Apache-2.0), a
  multilingual DistilBERT trained to land where CLIP puts the English words, so
  German (and 50 more languages) work too. Its 8-bit version on Apple Silicon.

Chosen over SigLIP 2 after comparing both on the user's photos: about as good, English
and German agree more often, 4x faster on the photos, about half a gigabyte instead of
two thirds, and no extra tokenizer library (app/scanner/clip_model.py has its own).

The files sit in the app's data folder next to the other models. Like
app/rotation_model.py, the only network access is download(), called only after the
user agreed to it; every file comes from a pinned revision and is checked against a
fixed size and SHA-256 fingerprint before it is used.
"""

from __future__ import annotations

import hashlib
import logging
import platform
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


_TEXT_REPO = "https://huggingface.co/sentence-transformers/clip-ViT-B-32-multilingual-v1/resolve/58edf8cada9e398793dca955574a48cbb7f18be2"
_IMAGE_REPO = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/d15189d7028b43f1d3e65039190477f6af591c2a"

IMAGE = ModelFile("clip_b32_vision.onnx", "fd6e1402a588279d1723c7534d4bcba5bc0b14b47dfab0e46f8c47b8270d7d40",
                  351_685_709, f"{_IMAGE_REPO}/onnx/vision_model.onnx")
# The 8-bit text model is built for Apple Silicon; elsewhere the full one (539 MB).
if platform.machine() == "arm64":
    TEXT = ModelFile("clip_multilingual_text_qint8_arm64.onnx",
                     "3bed77e83926519660b5c0833cb3321cfde952331edec4f7d501c7d384b8a8a7",
                     135_336_307, f"{_TEXT_REPO}/onnx/model_qint8_arm64.onnx")
else:  # pragma: no cover - the app runs on Apple Silicon
    TEXT = ModelFile("clip_multilingual_text.onnx",
                     "ca09969eb6e0f36fb1622654d1b47ac2025f576794f48b249a50b78d4b70373f",
                     539_049_415, f"{_TEXT_REPO}/onnx/model.onnx")
TEXT_PROJECTION = ModelFile("clip_multilingual_dense.safetensors",
                            "d12568dc7300970a4d3dbb49068ad16cd89b99840b74b026f8e48071e9414f74",
                            1_572_984, f"{_TEXT_REPO}/2_Dense/model.safetensors")
VOCABULARY = ModelFile("clip_multilingual_vocab.txt",
                       "fe0fda7c425b48c516fc8f160d594c8022a0808447475c1a7c6d6479763f310c",
                       995_526, f"{_TEXT_REPO}/vocab.txt")
MODELS = (IMAGE, TEXT, TEXT_PROJECTION, VOCABULARY)
SOURCE = ("CLIP ViT-B/32 (OpenAI, MIT) for pictures and the multilingual CLIP text model "
          "from sentence-transformers (Apache-2.0) for words, from huggingface.co")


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


def total_size() -> int:
    return sum(m.size for m in MODELS)


def status(config: AppConfig) -> dict:
    return {
        "installed": all(path_of(config, m).exists() for m in MODELS),
        "valid": is_ready(config),
        "path": str(config.models_dir),
        "size": total_size(),
        "source": SOURCE,
    }


def is_ready(config: AppConfig) -> bool:
    return all(_valid(path_of(config, m), m) for m in MODELS)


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
        if not _valid(path_of(config, model), model):
            temp = config.models_dir / (model.filename + ".part")
            shutil.copyfile(sources[model.filename], temp)
            _install(config, model, temp)


def download(config: AppConfig, progress=lambda done, total: None) -> None:
    """Fetch the models once (about 490 MB). Called only on the user's explicit request;
    progress(bytes done, bytes total) as it goes."""
    config.models_dir.mkdir(parents=True, exist_ok=True)
    total = total_size()
    done = sum(m.size for m in MODELS if _valid(path_of(config, m), m))
    for model in MODELS:
        if _valid(path_of(config, model), model):
            continue
        temp = config.models_dir / (model.filename + ".part")
        logger.info("Downloading content search model from %s", model.url)
        with urllib.request.urlopen(model.url, timeout=60) as response, open(temp, "wb") as out:
            for chunk in iter(lambda: response.read(1 << 20), b""):
                out.write(chunk)
                done += len(chunk)
                progress(done, total)
        _install(config, model, temp)
    logger.info("Content search models installed in %s", config.models_dir)
