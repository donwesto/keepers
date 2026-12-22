"""Keywords for what photos show ("Strand", "Fahrrad", ...), from a fixed list, learned
from the user's yes/no answers in the training center.

Each keyword starts as a content search (app/content_search.py) for its English words.
The user's answers (tag_decisions, kind "keyword", by content hash) then train a small
correction per keyword: a logistic regression on the photo's picture vector plus the
content search score, used once a keyword has KEYWORD_MIN_EACH yes and no answers. Its
accuracy is cross-validated on the answers and compared with the plain search on the
same answers. Every training is a numbered version that can be rolled back.

A photo has a keyword when the user said yes, or when the keyword's model (or, without
one, the plain search) says so -- never when the user said no. Searching for a
keyword's English or German name finds those photos. Keywords stay in the app; nothing
is written into the photos.
"""

from __future__ import annotations

import datetime
import json
import shutil
from dataclasses import dataclass

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import AppConfig
from app.content_search import content_index, matches
from app.db.models import TagDecision
from app.scanner import blur_classifier as bc
from app.scanner import model_history

KIND = "keyword"
KEYWORD_MIN_EACH = 4  # yes and no answers a keyword needs before it gets its own model
SCORE_WEIGHT = 8.0  # the search score counts like ~64 picture features after scaling
HEADS_NAME = "keyword_heads"


@dataclass(frozen=True)
class Keyword:
    key: str
    en: str  # what the picture model is asked ("a photo of ...")
    de: str


VOCABULARY = tuple(Keyword(*k) for k in [
    ("beach", "a beach", "Strand"), ("sea", "the sea", "Meer"), ("lake", "a lake", "See"),
    ("river", "a river", "Fluss"), ("mountains", "mountains", "Berge"), ("snow", "snow", "Schnee"),
    ("forest", "a forest", "Wald"), ("meadow", "a meadow", "Wiese"), ("garden", "a garden", "Garten"),
    ("flowers", "flowers", "Blumen"), ("sunset", "a sunset", "Sonnenuntergang"), ("night", "night", "Nacht"),
    ("city", "a city street", "Stadt"), ("church", "a church", "Kirche"), ("castle", "a castle", "Burg"),
    ("bridge", "a bridge", "Brücke"), ("bicycle", "a bicycle", "Fahrrad"), ("car", "a car", "Auto"),
    ("camper", "a camper van", "Wohnmobil"), ("bus", "a bus", "Bus"), ("train", "a train", "Zug"),
    ("airplane", "an airplane", "Flugzeug"), ("boat", "a boat", "Boot"), ("dog", "a dog", "Hund"),
    ("cat", "a cat", "Katze"), ("horse", "a horse", "Pferd"), ("cow", "a cow", "Kuh"), ("bird", "a bird", "Vogel"),
    ("food", "food on a plate", "Essen"), ("cake", "a cake", "Kuchen"), ("drinks", "drinks", "Getränke"),
    ("wedding", "a wedding", "Hochzeit"), ("bride", "a bride in a wedding dress", "Braut"),
    ("party", "a party", "Party"), ("dancing", "people dancing", "Tanzen"), ("concert", "a concert", "Konzert"),
    ("guitar", "a guitar", "Gitarre"), ("children", "children", "Kinder"), ("baby", "a baby", "Baby"),
    ("group", "a group photo", "Gruppenfoto"), ("portrait", "a portrait", "Porträt"), ("selfie", "a selfie", "Selfie"),
    ("skiing", "skiing", "Skifahren"), ("hiking", "hiking", "Wandern"), ("swimming", "swimming", "Schwimmen"),
    ("football", "football", "Fußball"), ("christmas", "christmas", "Weihnachten"),
    ("birthday", "a birthday", "Geburtstag"), ("fireworks", "fireworks", "Feuerwerk"),
    ("tent", "a tent", "Zelt"), ("document", "a document or a sign", "Dokument"),
    ("screenshot", "a screenshot", "Screenshot"),
])
BY_KEY = {k.key: k for k in VOCABULARY}


def keyword_for_text(text: str) -> Keyword | None:
    """The keyword whose English or German name the search text is."""
    wanted = " ".join(text.split()).lower()
    for k in VOCABULARY:
        if wanted in (k.key, k.de.lower(), k.en.lower().removeprefix("a ").removeprefix("an ")):
            return k
    return None


def _prompt(k: Keyword) -> str:
    return f"a photo of {k.en}"


# --- answers ----------------------------------------------------------------------------

def answers(session: Session, key: str | None = None) -> dict[str, dict[str, bool]]:
    """{keyword: {sha256: yes?}}, the latest answer per photo counting."""
    stmt = select(TagDecision.sha256, TagDecision.decision, TagDecision.signal).where(TagDecision.kind == KIND)
    result: dict[str, dict[str, bool]] = {}
    for sha, decision, signal in session.execute(stmt.order_by(TagDecision.id)):
        k = json.loads(signal or "{}").get("keyword")
        if k and (key is None or k == key):
            result.setdefault(k, {})[sha] = decision == "confirmed"
    return result


def answer(session: Session, photo_id: int, sha256: str, key: str, yes: bool, score: float | None) -> int:
    """Records the answer; returns its id (to take it back)."""
    if key not in BY_KEY:
        raise ValueError(f"Unknown keyword {key!r}")
    decision = TagDecision(kind=KIND, decision="confirmed" if yes else "rejected", sha256=sha256, photo_id=photo_id,
                           signal=json.dumps({"keyword": key, "score": score}))
    session.add(decision)
    session.flush()
    return decision.id


# --- the per-keyword models --------------------------------------------------------------

def heads_path(config: AppConfig, version: int | None = None):
    return config.models_dir / (f"{HEADS_NAME}_v{version}.npz" if version else f"{HEADS_NAME}.npz")


def read_meta(config: AppConfig) -> dict:
    try:
        return json.loads((config.models_dir / f"{HEADS_NAME}.json").read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _load_heads(config: AppConfig) -> dict[str, bc.BlurHead]:
    path = heads_path(config)
    if not path.exists():
        return {}
    data = np.load(path)
    heads = {}
    for key in {name.split("__")[0] for name in data.files}:
        heads[key] = bc.BlurHead(data[f"{key}__w"], float(data[f"{key}__b"]), data[f"{key}__mu"],
                                 data[f"{key}__sd"], data[f"{key}__scale"])
    return heads


def _features(vectors: np.ndarray, scores: np.ndarray) -> np.ndarray:
    return np.concatenate([vectors, scores[:, None]], axis=1).astype(np.float32)


def train(config: AppConfig, session: Session) -> dict:
    """Trains the correction of every keyword with enough answers; saves a new version."""
    all_answers = answers(session)
    saved, stats = {}, {}
    for key, given in all_answers.items():
        k = BY_KEY.get(key)
        if k is None:
            continue
        yes = sum(given.values())
        no = len(given) - yes
        stats[key] = {"yes": yes, "no": no}
        if yes < KEYWORD_MIN_EACH or no < KEYWORD_MIN_EACH:
            continue
        order, scores, vectors = content_index.scores(config, _prompt(k), list(given))
        if len(order) < 2 * KEYWORD_MIN_EACH:
            continue
        x = _features(vectors, scores)
        target = np.array([given[s] for s in order])
        args = {"n_measured": 1, "measured_weight": SCORE_WEIGHT, "l2": 1.0, "epochs": 300}
        out_of_sample = bc.cross_validate(x, target, folds=5, **args)
        plain = matches(scores) if len(scores) else np.zeros(0, bool)
        stats[key].update({
            "accuracy": round(float(((out_of_sample >= 0.5) == target).mean()), 4),
            "search_accuracy": round(float((plain == target).mean()), 4),
        })
        head = bc.BlurHead.train(x, target, **args)
        for part, value in (("w", head.w), ("b", np.array(head.b)), ("mu", head.mu), ("sd", head.sd), ("scale", head.scale)):
            saved[f"{key}__{part}"] = value
    meta = read_meta(config)
    version = meta.get("version", 0) + 1
    config.models_dir.mkdir(parents=True, exist_ok=True)
    np.savez(heads_path(config), **saved)
    shutil.copyfile(heads_path(config), heads_path(config, version))
    trained = [s for s in stats.values() if "accuracy" in s]
    meta = {
        "version": version,
        "trained_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "answers": sum(s["yes"] + s["no"] for s in stats.values()),
        "keywords_trained": len(trained),
        # Over the keywords with a model, weighted by their answers.
        "accuracy": _weighted(trained, "accuracy"),
        "search_accuracy": _weighted(trained, "search_accuracy"),
        "keywords": stats,
    }
    (config.models_dir / f"{HEADS_NAME}.json").write_text(json.dumps(meta, indent=2))
    model_history.record(config.models_dir, HEADS_NAME, meta)
    return meta


def _weighted(stats: list[dict], field: str) -> float | None:
    total = sum(s["yes"] + s["no"] for s in stats)
    return round(sum(s[field] * (s["yes"] + s["no"]) for s in stats) / total, 4) if total else None


def roll_back(config: AppConfig, session: Session, version: int) -> dict:
    source = heads_path(config, version)
    if not source.exists():
        raise LookupError(f"Version {version} isn't kept any more")
    shutil.copyfile(source, heads_path(config))
    entry = next((e for e in model_history.read(config.models_dir, HEADS_NAME) if e.get("version") == version), {})
    meta = {**entry, "version": version, "rolled_back_at": datetime.datetime.now().isoformat(timespec="seconds"),
            # counted as trained on today's answers, so it isn't replaced right away
            "answers": sum(len(v) for v in answers(session).values())}
    (config.models_dir / f"{HEADS_NAME}.json").write_text(json.dumps(meta, indent=2))
    return meta


# --- which photos have a keyword ---------------------------------------------------------

def predictions(config: AppConfig, key: str, library: list[str]) -> tuple[list[str], np.ndarray, np.ndarray, bool]:
    """(hashes, P(has it) -- 1/0 from the plain search without a model --, the search
    score, whether the keyword's own model was used)."""
    k = BY_KEY[key]
    order, scores, vectors = content_index.scores(config, _prompt(k), library)
    head = _load_heads(config).get(key)
    if head is not None and len(order):
        return order, head.proba(_features(vectors, scores)), scores, True
    return order, matches(scores).astype(np.float32), scores, False


def photos_with(config: AppConfig, session: Session, key: str, library: list[str]) -> dict[str, float]:
    """{sha256: score} of the library photos that have the keyword, the user's yes first."""
    given = answers(session, key).get(key, {})
    order, probability, scores, _ = predictions(config, key, library)
    in_library = set(library)
    result = {sha: 1.0 for sha, yes in given.items() if yes and sha in in_library}
    for i in np.argsort(-scores):
        sha = order[i]
        if probability[i] >= 0.5 and sha not in given:
            result[sha] = round(float(scores[i]), 4)
    return result
