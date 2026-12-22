"""Pictures and words as 512 numbers in the same space (content search).

ImageEncoder turns a photo's cached thumbnail into a unit vector, TextEncoder a search
text; their dot product says how well the words describe the picture. Models:
app/content_models.py. Runs on onnxruntime, offline.

The text model's tokenizer (BERT WordPiece, cased, multilingual) is written out here
instead of adding a tokenizer library; tests compare it with the reference output.
The picture vectors are cached per content hash (one small .npy per photo), like the
rotation check's features.
"""

from __future__ import annotations

import json
import struct
import threading
import unicodedata
from pathlib import Path

import numpy as np
from PIL import Image

EMBEDDING_SIZE = 512
_IMAGE_SIZE = 224
_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
_STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)
MAX_TOKENS = 128


def _unit(v: np.ndarray) -> np.ndarray:
    norm = np.linalg.norm(v, axis=-1, keepdims=True)
    return (v / np.maximum(norm, 1e-12)).astype(np.float32)


def _session(path: str):
    import onnxruntime as ort  # only needed once content search is set up

    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.log_severity_level = 3
    return ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])


# --- pictures ---------------------------------------------------------------------------

def image_input(image: Image.Image) -> np.ndarray:
    """CLIP's preprocessing: shorter side to 224 (bicubic), centre crop, normalise."""
    image = image.convert("RGB")
    w, h = image.size
    scale = _IMAGE_SIZE / min(w, h)
    image = image.resize((max(_IMAGE_SIZE, round(w * scale)), max(_IMAGE_SIZE, round(h * scale))), Image.BICUBIC)
    w, h = image.size
    left, top = (w - _IMAGE_SIZE) // 2, (h - _IMAGE_SIZE) // 2
    image = image.crop((left, top, left + _IMAGE_SIZE, top + _IMAGE_SIZE))
    return ((np.asarray(image, np.float32) / 255 - _MEAN) / _STD).transpose(2, 0, 1)


class ImageEncoder:
    def __init__(self, model_path: str) -> None:
        self._session = _session(model_path)

    def embed(self, images: list[Image.Image]) -> np.ndarray:
        """(n, 512) unit vectors."""
        batch = np.stack([image_input(im) for im in images])
        return _unit(self._session.run(None, {"pixel_values": batch})[0])


# --- words ------------------------------------------------------------------------------

def _is_punctuation(ch: str) -> bool:
    cp = ord(ch)
    if 33 <= cp <= 47 or 58 <= cp <= 64 or 91 <= cp <= 96 or 123 <= cp <= 126:
        return True
    return unicodedata.category(ch).startswith("P")


def _is_cjk(cp: int) -> bool:
    return (0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or 0x20000 <= cp <= 0x2A6DF or 0x2A700 <= cp <= 0x2B73F
            or 0x2B740 <= cp <= 0x2B81F or 0x2B820 <= cp <= 0x2CEAF or 0xF900 <= cp <= 0xFAFF or 0x2F800 <= cp <= 0x2FA1F)


class WordPiece:
    """BERT's tokenizer as the multilingual model uses it: no lower-casing, accents
    kept, punctuation and CJK characters split off, then greedy longest-match pieces."""

    def __init__(self, vocab_path: str | Path) -> None:
        tokens = Path(vocab_path).read_text(encoding="utf-8").split("\n")
        self.vocab = {t: i for i, t in enumerate(tokens) if t}
        self.cls, self.sep, self.unk = self.vocab["[CLS]"], self.vocab["[SEP]"], self.vocab["[UNK]"]

    @staticmethod
    def _words(text: str) -> list[str]:
        cleaned = []
        for ch in text:
            cp = ord(ch)
            if cp == 0 or cp == 0xFFFD or (unicodedata.category(ch) in ("Cc", "Cf") and ch not in "\t\n\r"):
                continue
            if ch in " \t\n\r" or unicodedata.category(ch) == "Zs":
                cleaned.append(" ")
            elif _is_cjk(cp):
                cleaned.append(f" {ch} ")
            else:
                cleaned.append(ch)
        words = []
        for chunk in "".join(cleaned).split():
            current = ""
            for ch in chunk:
                if _is_punctuation(ch):
                    if current:
                        words.append(current)
                    words.append(ch)
                    current = ""
                else:
                    current += ch
            if current:
                words.append(current)
        return words

    def _pieces(self, word: str) -> list[int]:
        if len(word) > 100:
            return [self.unk]
        pieces, start = [], 0
        while start < len(word):
            end = len(word)
            while end > start:
                piece = word[start:end] if start == 0 else "##" + word[start:end]
                if piece in self.vocab:
                    pieces.append(self.vocab[piece])
                    break
                end -= 1
            if end == start:
                return [self.unk]
            start = end
        return pieces

    def encode(self, text: str) -> list[int]:
        ids = [i for word in self._words(text) for i in self._pieces(word)]
        return [self.cls, *ids[:MAX_TOKENS - 2], self.sep]


def read_safetensors(path: str | Path) -> dict[str, np.ndarray]:
    """The few float32 tensors of a .safetensors file (8-byte header size, JSON, data)."""
    data = Path(path).read_bytes()
    size = struct.unpack("<Q", data[:8])[0]
    header = json.loads(data[8:8 + size])
    tensors = {}
    for name, info in header.items():
        if name == "__metadata__":
            continue
        if info["dtype"] != "F32":
            raise ValueError(f"Unexpected tensor type {info['dtype']}")
        start, end = info["data_offsets"]
        tensors[name] = np.frombuffer(data[8 + size + start:8 + size + end], np.float32).reshape(info["shape"])
    return tensors


class TextEncoder:
    """Multilingual DistilBERT, mean of its token outputs, then a 768 -> 512 projection."""

    def __init__(self, model_path: str, projection_path: str, vocab_path: str) -> None:
        self._session = _session(model_path)
        self._projection = next(iter(read_safetensors(projection_path).values()))  # (512, 768)
        self.tokenizer = WordPiece(vocab_path)

    def embed(self, text: str) -> np.ndarray:
        ids = np.array([self.tokenizer.encode(text)], np.int64)
        hidden = self._session.run(None, {"input_ids": ids, "attention_mask": np.ones_like(ids)})[0][0]
        return _unit(hidden.mean(axis=0) @ self._projection.T)


_shared: dict[tuple, object] = {}
_shared_lock = threading.Lock()


def shared(kind, *paths: str):
    """One encoder per model, loaded on first use (a few hundred MB each)."""
    key = (kind.__name__, *paths)
    with _shared_lock:
        if key not in _shared:
            _shared[key] = kind(*paths)
        return _shared[key]


# --- cached picture vectors ---------------------------------------------------------------

def embedding_path(embeddings_dir: Path, sha256: str) -> Path:
    return embeddings_dir / f"{sha256}.npy"


def save_embedding(embeddings_dir: Path, sha256: str, vector: np.ndarray) -> None:
    embeddings_dir.mkdir(parents=True, exist_ok=True)
    np.save(embedding_path(embeddings_dir, sha256), vector.astype(np.float16))


def load_embedding(embeddings_dir: Path, sha256: str) -> np.ndarray | None:
    try:
        return np.load(embedding_path(embeddings_dir, sha256)).astype(np.float32)
    except (FileNotFoundError, ValueError):
        return None
