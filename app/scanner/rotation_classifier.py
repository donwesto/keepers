"""Which way up does a photo belong? A small classifier on top of a pretrained model.

Read-only and offline, like the rest of the scanner: it reads cached thumbnails and
returns suggestions; it never touches a photo file (rotating is always a separate,
explicit user action via app/safe_file_operations.py).

- Features: MobileNetV2 (ImageNet-pretrained, see app/rotation_model.py), run with
  OpenCV's DNN module. Each thumbnail is described in all four orientations
  (0/90/180/270 degrees clockwise) by 1280 numbers each, cached per content hash.
- Head: a 4-way softmax regression ("this view is turned k quarter turns clockwise
  from upright"), trained on the user's own photos -- each assumed-upright photo
  gives four labelled views for free -- plus their rotation decisions, weighted higher.
- Prediction combines the four views (test-time augmentation). Their log-probabilities
  are AVERAGED, not summed: summing treats the four views as independent evidence and
  makes the model claim ~100% on nearly everything (seen in experiments/rotation/).
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

FEATURE_LAYER = "onnx_node!GlobalAveragePool_97"  # 1280-d pooled features
_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
_INPUT = 224


# --- features -----------------------------------------------------------------------

def _letterbox(img: np.ndarray) -> np.ndarray:
    """Whole photo, aspect kept, on a neutral square (stretching would leak orientation)."""
    h, w = img.shape[:2]
    scale = _INPUT / max(h, w)
    resized = cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
    canvas = np.full((_INPUT, _INPUT, 3), (_MEAN[::-1] * 255).astype(np.uint8), dtype=np.uint8)
    y, x = (_INPUT - resized.shape[0]) // 2, (_INPUT - resized.shape[1]) // 2
    canvas[y:y + resized.shape[0], x:x + resized.shape[1]] = resized
    return canvas


def rotate_cw(img: np.ndarray, quarter_turns: int) -> np.ndarray:
    return np.rot90(img, k=-quarter_turns).copy()


class Featurizer:
    """One model per process. One image per forward pass: the model file's final
    Reshape has batch size 1 baked in, and OpenCV validates the whole graph."""

    def __init__(self, model_path: Path) -> None:
        self._net = cv2.dnn.readNetFromONNX(str(model_path))

    def views(self, img_bgr: np.ndarray) -> np.ndarray:
        """(4, 1280) float32: the photo turned 0/1/2/3 quarter turns clockwise."""
        out = []
        for k in range(4):
            rgb = cv2.cvtColor(_letterbox(rotate_cw(img_bgr, k)), cv2.COLOR_BGR2RGB).astype(np.float32) / 255
            self._net.setInput(((rgb - _MEAN) / _STD).transpose(2, 0, 1)[None].copy())
            out.append(self._net.forward(FEATURE_LAYER).reshape(-1))
        return np.stack(out)

    def embed(self, crop_bgr: np.ndarray) -> np.ndarray:
        """(1280,) float32 for one square crop, scaled to the model's input size (used by
        the blur check to look at details the thumbnail can't show)."""
        resized = cv2.resize(crop_bgr, (_INPUT, _INPUT), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255
        self._net.setInput(((rgb - _MEAN) / _STD).transpose(2, 0, 1)[None].copy())
        return self._net.forward(FEATURE_LAYER).reshape(-1)


@functools.lru_cache(maxsize=1)
def featurizer_for(model_path: str) -> Featurizer:
    return Featurizer(Path(model_path))


def feature_path(features_dir: Path, sha256: str) -> Path:
    return features_dir / f"{sha256}.npy"


def load_features(features_dir: Path, sha256: str) -> np.ndarray | None:
    path = feature_path(features_dir, sha256)
    try:
        return np.load(path).astype(np.float32)
    except (FileNotFoundError, ValueError, OSError):
        return None


def save_features(features_dir: Path, sha256: str, views: np.ndarray) -> None:
    features_dir.mkdir(parents=True, exist_ok=True)
    np.save(feature_path(features_dir, sha256), views.astype(np.float16))  # ~10 KB per photo


# --- the trainable head ---------------------------------------------------------------

class RotationHead:
    """4-way softmax regression on standardized features (a few thousand numbers)."""

    def __init__(self, w: np.ndarray, b: np.ndarray, mu: np.ndarray, sd: np.ndarray) -> None:
        self.w, self.b, self.mu, self.sd = w, b, mu, sd

    @classmethod
    def train(cls, x: np.ndarray, y: np.ndarray, weights: np.ndarray | None = None,
              l2: float = 1e-3, epochs: int = 400, lr: float = 0.05) -> "RotationHead":
        weights = np.ones(len(y), np.float32) if weights is None else weights.astype(np.float32)
        weights = weights / weights.mean()
        mu, sd = x.mean(0), x.std(0) + 1e-6
        z = ((x - mu) / sd).astype(np.float32)
        n, d = z.shape
        w, b = np.zeros((d, 4), np.float32), np.zeros(4, np.float32)
        onehot = np.eye(4, dtype=np.float32)[y]
        m_w = v_w = np.zeros_like(w)
        m_b = v_b = np.zeros_like(b)
        for t in range(1, epochs + 1):  # full-batch Adam
            err = (_softmax(z @ w + b) - onehot) * weights[:, None]
            g_w = z.T @ err / n + l2 * w
            g_b = err.mean(0)
            m_w, v_w = 0.9 * m_w + 0.1 * g_w, 0.999 * v_w + 0.001 * g_w**2
            m_b, v_b = 0.9 * m_b + 0.1 * g_b, 0.999 * v_b + 0.001 * g_b**2
            step = lr * np.sqrt(1 - 0.999**t) / (1 - 0.9**t)
            w -= step * m_w / (np.sqrt(v_w) + 1e-8)
            b -= step * m_b / (np.sqrt(v_b) + 1e-8)
        return cls(w, b, mu, sd)

    def proba(self, x: np.ndarray) -> np.ndarray:
        return _softmax(((x - self.mu) / self.sd) @ self.w + self.b)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, w=self.w, b=self.b, mu=self.mu, sd=self.sd)

    @classmethod
    def load(cls, path: Path) -> "RotationHead":
        d = np.load(path)
        return cls(d["w"], d["b"], d["mu"], d["sd"])


def _softmax(logits: np.ndarray) -> np.ndarray:
    e = np.exp(logits - logits.max(-1, keepdims=True))
    return e / e.sum(-1, keepdims=True)


def predict(head: RotationHead, views: np.ndarray) -> np.ndarray:
    """P(photo is turned k quarter turns clockwise from upright), shape (n, 4), from
    (n, 4, d) views. View j of a photo at state k is at state (k + j) % 4, so each
    view votes for k; the votes' log-probabilities are averaged (see module doc)."""
    log_p = np.zeros((views.shape[0], 4))
    for j in range(4):
        p_j = head.proba(views[:, j])
        log_p += np.log(p_j[:, [(k + j) % 4 for k in range(4)]] + 1e-9)
    return _softmax(log_p / 4)


def fix_cw_degrees(state: int) -> int:
    """Turned `state` quarter turns clockwise -> rotate this far clockwise to fix it."""
    return (4 - state) % 4 * 90


def state_for_fix(fix_cw: int) -> int:
    """Inverse of fix_cw_degrees: a photo that needed `fix_cw` degrees was at this state."""
    return (4 - fix_cw // 90) % 4


@dataclass
class Suggestion:
    degrees: int | None  # rotate this far clockwise; None = looks upright / not sure enough
    confidence: float  # probability of the most likely state


def suggest(probs: np.ndarray, threshold: float, threshold_180: float) -> Suggestion:
    state = int(probs.argmax())
    confidence = float(probs[state])
    if state == 0:
        return Suggestion(None, confidence)
    needed = threshold_180 if state == 2 else threshold
    return Suggestion(fix_cw_degrees(state) if confidence >= needed else None, confidence)


def accuracy_on_views(head: RotationHead, views: np.ndarray) -> float:
    """Synthetic accuracy: every photo in all four states (its views re-indexed)."""
    if len(views) == 0:
        return 0.0
    correct = 0
    for k in range(4):
        state_views = views[:, [(k + j) % 4 for j in range(4)]]
        correct += int((predict(head, state_views).argmax(1) == k).sum())
    return correct / (4 * len(views))
