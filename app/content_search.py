"""Search photos by what they show: a text -> the library photos it describes, best first.

The photos' vectors (app/scanner/content_job.py) are held in memory as one matrix; a
search is one matrix-vector product. Some pictures (a menu card, a plank of wood) are
close to almost any word. So each photo's score is measured against its own baseline:
its average similarity to a bank of everyday words. On the user's photos that put the
real matches 0.05-0.09 above their baselines and photos of things that aren't in the
library (an elephant, a cow) at 0.03 or below -- MIN_SCORE sits in between.

A photo must also stand out from the library for this text (MIN_STANDOUT standard
deviations): in a library of wedding photos "Braut" describes nearly every photo a
little. When nothing stands out that much, the photos closest to the best match are
shown (NEAR_TOP) -- for "Hochzeitstorte" the cake and the cake cutting.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np

from app import content_models as cm
from app import model_switches
from app.config import AppConfig
from app.scanner import clip_model

logger = logging.getLogger("keepers.app")

MIN_SCORE = 0.04
MIN_STANDOUT = 2.5
NEAR_TOP = 0.01
_STANDOUT_FROM = 50  # photos; with fewer, "standing out" means little
MAX_RESULTS = 1000
_WORD_BANK = (
    "person people man woman child baby face portrait group crowd house building street city road tree forest "
    "field grass mountain lake river sea water sky cloud sun night light room table chair food drink glass bottle "
    "plate car bus train bicycle boat plane animal dog cat horse bird flower plant garden dress suit shirt hat shoes "
    "bag phone screen book paper sign text wall door window floor kitchen bed sofa church tower bridge beach sand "
    "snow rock stone wood metal fire candle cake fruit bread coffee wine beer music guitar party dance wedding ring "
    "hand hair eye smile kiss hug flag map ticket menu"
).split()


def text_encoder(config: AppConfig) -> clip_model.TextEncoder:
    return clip_model.shared(clip_model.TextEncoder, str(cm.path_of(config, cm.TEXT)),
                             str(cm.path_of(config, cm.TEXT_PROJECTION)), str(cm.path_of(config, cm.VOCABULARY)))


def matches(scores: np.ndarray, min_score: float = MIN_SCORE) -> np.ndarray:
    """Which scores count as "shows it" (see the module docstring)."""
    keep = scores >= min_score
    if len(scores) >= _STANDOUT_FROM and keep.any():
        standout = keep & (scores >= scores.mean() + MIN_STANDOUT * scores.std())
        keep = standout if standout.any() else keep & (scores >= scores.max() - NEAR_TOP)
    return keep


class ContentIndex:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._vectors: dict[str, np.ndarray] = {}
        self._matrix: np.ndarray | None = None
        self._baseline: np.ndarray | None = None
        self._order: list[str] = []
        self._bank: np.ndarray | None = None
        self._queries: OrderedDict[str, np.ndarray] = OrderedDict()

    def forget(self) -> None:
        with self._lock:
            self._vectors.clear()
            self._matrix = None

    def add(self, sha256: str, vector: np.ndarray) -> None:
        with self._lock:
            self._vectors[sha256] = vector.astype(np.float32)
            self._matrix = None

    def _word_bank(self, config: AppConfig) -> np.ndarray:
        if self._bank is None:
            key = hashlib.sha256((cm.TEXT.sha256 + " ".join(_WORD_BANK)).encode()).hexdigest()[:12]
            path = config.models_dir / f"content_word_bank_{key}.npy"
            if path.exists():
                self._bank = np.load(path)
            else:
                encoder = text_encoder(config)
                self._bank = np.stack([encoder.embed(w) for w in _WORD_BANK])
                path.parent.mkdir(parents=True, exist_ok=True)
                np.save(path, self._bank)
        return self._bank

    def _query(self, config: AppConfig, text: str) -> np.ndarray:
        key = " ".join(text.split()).lower()
        if key not in self._queries:
            self._queries[key] = text_encoder(config).embed(text)
            if len(self._queries) > 64:
                self._queries.popitem(last=False)
        self._queries.move_to_end(key)
        return self._queries[key]

    def _load(self, embeddings_dir: Path, shas: list[str]) -> None:
        missing = [s for s in shas if s not in self._vectors]
        for sha in missing:
            vector = clip_model.load_embedding(embeddings_dir, sha)
            if vector is not None:
                self._vectors[sha] = vector
        if missing:
            self._matrix = None

    def scores(self, config: AppConfig, text: str, shas: list[str]) -> tuple[list[str], np.ndarray, np.ndarray]:
        """(hashes, their score for `text` above their own baseline, their vectors) for
        the photos among `shas` that have a vector."""
        with self._lock:
            self._load(config.content_embeddings_dir, shas)
            if self._matrix is None:
                self._order = list(self._vectors)
                self._matrix = np.stack([self._vectors[s] for s in self._order]) if self._order else np.empty((0, 512), np.float32)
                self._baseline = (self._matrix @ self._word_bank(config).T).mean(axis=1) if self._order else np.empty(0)
            query = self._query(config, text)
            wanted = set(shas)
            rows = [i for i, s in enumerate(self._order) if s in wanted]
            matrix = self._matrix[rows]
            return [self._order[i] for i in rows], matrix @ query - self._baseline[rows], matrix

    def search(self, config: AppConfig, text: str, shas: list[str], min_score: float = MIN_SCORE) -> dict[str, float]:
        """{sha256: score} of the photos among `shas` that `text` describes, best first."""
        if not text.strip() or not shas:
            return {}
        order, scores, _ = self.scores(config, text, shas)
        keep = matches(scores, min_score)
        hits: dict[str, float] = {}
        for i in np.argsort(-scores):
            if not keep[i] or len(hits) >= MAX_RESULTS:
                break
            hits[order[i]] = round(float(scores[i]), 4)
        return hits


content_index = ContentIndex()


def warm_up(config: AppConfig, library_shas) -> None:
    """Once content search is set up: loads the text model and the photos' vectors ahead
    of the first search (a few seconds), in the background. library_shas() lists them."""
    def run():
        try:
            if model_switches.enabled(config, "content") and cm.is_ready(config):  # checks the fingerprints: reads the models once
                content_index.search(config, "photo", library_shas())
        except Exception:  # noqa: BLE001 - the first real search simply loads them itself
            logger.exception("Couldn't prepare content search")

    threading.Thread(target=run, daemon=True).start()
