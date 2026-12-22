"""The learned blur check: P(blurry) per photo, trained on the user's sharp/blurry verdicts.

What a photo is described by:
- the MobileNetV2 features the rotation check already computes from the thumbnail
  (cached per content hash; the upright view). They capture what is in the photo and
  how it looks overall -- strong blur and shake are visible even at thumbnail size.
- a few measured values: the sharpness measure (quality_technical.compute_sharpness),
  the old whole-frame texture value, brightness and contrast. They see fine detail the
  thumbnail can't. Among 1280 image features they would hardly count, so after
  standardizing they're scaled up (with the L2 penalty, scaling a feature by c makes it
  c^2 times cheaper to use). On the user's first verdicts this mix was clearly better
  than either part alone (cross-validated AUC about 0.83, vs 0.76 and 0.73).

The model is a logistic regression with sharp and blurry weighted equally, so 0.5
means "as likely blurry as sharp" however many of each the user judged. Its quality is
always reported from cross-validation: every verdict is predicted by a model that
didn't see it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

MEASURED_WEIGHT = 5.5  # ~sqrt(30): measured values count like 30 image features each
MEASURED_NAMES = ("sharpness", "sharpness_unknown", "log_texture", "brightness", "contrast")


def measured_features(sharpness: float | None, laplacian_variance: float | None,
                      mean_brightness: float | None, contrast_stddev: float | None) -> np.ndarray:
    """The measured values as a fixed-length vector; missing ones become NaN and are
    filled with the training mean (sharpness None = "too little detail" is its own flag)."""
    return np.array([
        np.nan if sharpness is None else sharpness,
        1.0 if sharpness is None else 0.0,
        np.nan if laplacian_variance is None else np.log1p(max(laplacian_variance, 0.0)),
        np.nan if mean_brightness is None else mean_brightness,
        np.nan if contrast_stddev is None else contrast_stddev,
    ], np.float32)


def feature_vector(image_features: np.ndarray, measured: np.ndarray) -> np.ndarray:
    return np.concatenate([image_features.astype(np.float32), measured])


@dataclass
class BlurHead:
    w: np.ndarray
    b: float
    mu: np.ndarray
    sd: np.ndarray
    scale: np.ndarray  # per-feature multiplier after standardizing

    @classmethod
    def train(cls, x: np.ndarray, blurry: np.ndarray, l2: float = 1.0, epochs: int = 500, lr: float = 0.05,
              n_measured: int = len(MEASURED_NAMES), measured_weight: float = MEASURED_WEIGHT) -> "BlurHead":
        """blurry: the positive class. The last n_measured columns are scaled up by
        measured_weight (also used for other yes/no models, e.g. keywords)."""
        present = ~np.isnan(x)  # a column can be all missing, e.g. face crops when no verdict photo has a face
        mu = np.where(present, x, 0.0).sum(axis=0) / np.maximum(present.sum(axis=0), 1)
        filled = np.where(np.isnan(x), mu, x)
        sd = filled.std(axis=0) + 1e-6
        scale = np.ones(x.shape[1], np.float32)
        if n_measured:
            scale[-n_measured:] = measured_weight
        z = ((filled - mu) / sd * scale).astype(np.float32)
        t = blurry.astype(np.float32)
        # Sharp and blurry count equally in total, however many of each were judged.
        n_blurry = max(1.0, float(t.sum()))
        n_sharp = max(1.0, float(len(t) - t.sum()))
        weights = np.where(t > 0, len(t) / (2 * n_blurry), len(t) / (2 * n_sharp)).astype(np.float32)
        w = np.zeros(z.shape[1], np.float32)
        b = 0.0
        m_w = v_w = np.zeros_like(w)
        m_b = v_b = 0.0
        for step_no in range(1, epochs + 1):  # full-batch Adam, like the rotation head
            p = 1 / (1 + np.exp(-(z @ w + b)))
            err = (p - t) * weights
            g_w = z.T @ err / len(t) + l2 * w
            g_b = float(err.mean())
            m_w, v_w = 0.9 * m_w + 0.1 * g_w, 0.999 * v_w + 0.001 * g_w**2
            m_b, v_b = 0.9 * m_b + 0.1 * g_b, 0.999 * v_b + 0.001 * g_b**2
            step = lr * np.sqrt(1 - 0.999**step_no) / (1 - 0.9**step_no)
            w -= step * m_w / (np.sqrt(v_w) + 1e-8)
            b -= step * m_b / (np.sqrt(v_b) + 1e-8)
        return cls(w, float(b), mu.astype(np.float32), sd.astype(np.float32), scale)

    def proba(self, x: np.ndarray) -> np.ndarray:
        filled = np.where(np.isnan(x), self.mu, x)
        z = (filled - self.mu) / self.sd * self.scale
        return 1 / (1 + np.exp(-(z @ self.w + self.b)))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, w=self.w, b=np.array(self.b), mu=self.mu, sd=self.sd, scale=self.scale)

    @classmethod
    def load(cls, path: Path) -> "BlurHead":
        d = np.load(path)
        return cls(d["w"], float(d["b"]), d["mu"], d["sd"], d["scale"])


def auc(scores: np.ndarray, blurry: np.ndarray) -> float | None:
    """Chance that a random blurry photo scores higher than a random sharp one."""
    pos, neg = scores[blurry], scores[~blurry]
    if len(pos) == 0 or len(neg) == 0:
        return None
    greater = (pos[:, None] > neg[None, :]).sum() + 0.5 * (pos[:, None] == neg[None, :]).sum()
    return float(greater / (len(pos) * len(neg)))


def cross_validate(x: np.ndarray, blurry: np.ndarray, folds: int = 10, seed: int = 0, **train_args) -> np.ndarray:
    """Out-of-sample P(blurry) for every verdict: each fold is predicted by a model
    trained on the others."""
    order = np.random.default_rng(seed).permutation(len(blurry))
    out = np.zeros(len(blurry), np.float32)
    for held_out in np.array_split(order, min(folds, len(blurry))):
        train = np.setdiff1d(order, held_out)
        out[held_out] = BlurHead.train(x[train], blurry[train], **train_args).proba(x[held_out])
    return out
