"""Whether a photo really needs turning: the rotation model's opinion weighed against
other evidence, learned from the user's own rotation answers.

The model alone flags far more photos that are fine than ones that aren't: turned-wrong
photos are rare, and its confidence hardly separates the two (on the user's answers,
about one in five flagged photos really needed turning, at any confidence). What does
separate them, measured on those answers:

- faces: a face found the right way up is a strong sign the photo is fine; faces found
  only once the photo is turned are the strongest sign it isn't (and say which way);
- the camera: some record which way up they were held reliably (the user never had to
  turn a single photo of theirs), others -- old compacts, phones pointed at a table --
  often don't. Learned per camera from the answers, smoothed towards the overall rate;
- no camera data at all (screenshots, messenger copies): practically never turned wrong.

Only photos face search has looked at are learned from and tagged (when it is set up):
whether it looked says nothing about the photo -- photos turned before face search
existed were never looked at in their old orientation -- and the faces are the
strongest evidence. A photo is weighed again once face search has looked at it.

A small logistic regression combines them into P(needs turning). Its precision is
measured out of sample -- the rotation model's own score for each answer comes from a
model trained without that answer's folder -- and a photo is only tagged "Needs
rotation" above the threshold where that precision reaches TARGET_PRECISION. Below it,
nothing is tagged: the training center asks instead.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from app.scanner import blur_classifier as bc
from app.scanner import rotation_classifier as rc

TARGET_PRECISION = 0.8  # of the photos tagged, at least this share really needs turning
# Only photos the rotation model itself leans towards "turned" are weighed at all: the
# user's answers are about such photos, so that's where what was learned holds.
MODEL_GATE = 0.5
MIN_POSITIVE, MIN_NEGATIVE = 10, 50  # answers needed before the combination is learned
CAMERA_PRIOR_WEIGHT = 20  # a camera's own answers count against this many "typical" ones
MIN_FACE_SCORE = 0.8  # detector confidence for a face to count as evidence
NAMES = ("model", "face_upright", "faces_turned_only", "no_camera", "camera")
FILE, META = "rotation_evidence.npz", "rotation_evidence.json"
THRESHOLD_STEPS = tuple(round(0.30 + 0.05 * i, 2) for i in range(14))  # 0.30 .. 0.95


@dataclass
class Faces:
    looked: bool = False  # face search has looked at the picture
    upright: bool = False  # a face was found the right way up
    turned: Counter = field(default_factory=Counter)  # degrees clockwise the picture was turned to find faces


def faces_by_sha(rows) -> dict[str, Faces]:
    """From (sha256, turned, score, person_source) rows of the faces table, plus the
    hashes face search looked at (rows with turned None)."""
    result: dict[str, Faces] = defaultdict(Faces)
    for sha, turned, score, source in rows:
        evidence = result[sha]
        evidence.looked = True
        if turned is None or source == "not_face" or (score is not None and score < MIN_FACE_SCORE):
            continue
        if turned == 0:
            evidence.upright = True
        else:
            evidence.turned[int(turned)] += 1
    return result


@dataclass
class Cameras:
    """Per camera: how often the user's answers said a flagged photo needed turning."""
    counts: dict[str, list[int]]  # camera -> [needed turning, answers]
    base_rate: float

    @classmethod
    def from_answers(cls, answers: list[tuple[str | None, bool]]) -> "Cameras":
        counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for camera, needed in answers:
            if camera:
                counts[camera][0] += int(needed)
                counts[camera][1] += 1
        total = len(answers)
        base = (sum(needed for _, needed in answers) + 1) / (total + 2)
        return cls(dict(counts), base)

    def rate(self, camera: str | None, leave_out: bool | None = None) -> float:
        """Smoothed share of this camera's answers that needed turning; leave_out drops
        one answer of the camera (the one being predicted, when learning)."""
        needed, total = self.counts.get(camera or "", (0, 0))
        if leave_out is not None and total:
            needed, total = needed - int(leave_out), total - 1
        return (needed + CAMERA_PRIOR_WEIGHT * self.base_rate) / (total + CAMERA_PRIOR_WEIGHT)

    def describe(self, camera: str | None) -> str | None:
        needed, total = self.counts.get(camera or "", (0, 0))
        if total < 5:
            return None
        return f"{camera}: {needed} of {total} flagged photos needed turning"


def _logit(p: np.ndarray | float) -> np.ndarray:
    p = np.clip(np.asarray(p, np.float64), 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def features(model_p_turn: np.ndarray, faces: list[Faces], cameras: list[str | None],
             camera_rates: np.ndarray) -> np.ndarray:
    """One row per photo, in the order of NAMES."""
    return np.column_stack([
        _logit(model_p_turn),
        [float(f.upright) for f in faces],
        [float(f.looked and not f.upright and bool(f.turned)) for f in faces],
        [float(c == "") for c in cameras],
        _logit(camera_rates),
    ]).astype(np.float32)


def direction(model_probs: np.ndarray, faces: Faces) -> int:
    """Degrees to turn clockwise: where the faces were found, else the model's most
    likely way other than "as it is"."""
    if faces.turned and not faces.upright:
        return faces.turned.most_common(1)[0][0]
    return rc.fix_cw_degrees(int(np.argmax(model_probs[1:]) + 1))


def reason(p_model: float, faces: Faces, camera: str | None, cameras: Cameras) -> str:
    parts = []
    if faces.looked and faces.turned and not faces.upright:
        parts.append("faces only found with the photo turned")
    parts.append(f"rotation model {round(p_model * 100)}% sure")
    if camera == "":
        parts.append("no camera data")
    elif (text := cameras.describe(camera)) is not None:
        parts.append(text)
    return " · ".join(parts)


# --- learning and measuring -----------------------------------------------------------------

def precision_steps(probability: np.ndarray, truth: np.ndarray) -> list[dict]:
    steps = []
    for t in THRESHOLD_STEPS:
        tagged = probability >= t
        n = int(tagged.sum())
        right = int((tagged & truth).sum())
        steps.append({"threshold": t, "tagged": n, "right": right,
                      "precision": round(right / n, 4) if n else None,
                      "recall": round(right / int(truth.sum()), 4) if truth.sum() else None})
    return steps


def choose_threshold(steps: list[dict]) -> float | None:
    """The lowest threshold whose measured precision reaches the target (with at least
    a few photos tagged, so one lucky hit doesn't count); None if none does."""
    for step in steps:
        if step["precision"] is not None and step["tagged"] >= 5 and step["precision"] >= TARGET_PRECISION:
            return step["threshold"]
    return None


def learn(x: np.ndarray, truth: np.ndarray, gated: np.ndarray) -> tuple[bc.BlurHead, dict]:
    """The combination and how well it does on answers it didn't see. gated: the
    answers the rotation model (trained without them) leans towards "turned" on -- the
    only ones that can be tagged; the others count as not tagged."""
    args = {"n_measured": 0, "l2": 1.0, "epochs": 600}
    out_of_sample = np.zeros(len(truth), np.float32)
    out_of_sample[gated] = bc.cross_validate(x[gated], truth[gated], folds=10, **args)
    steps = precision_steps(out_of_sample, truth)
    threshold = choose_threshold(steps)
    head = bc.BlurHead.train(x[gated], truth[gated], **args)
    chosen = next((s for s in steps if s["threshold"] == threshold), None)
    return head, {
        "answers": int(len(truth)), "needed_turning": int(truth.sum()),
        "gated": int(gated.sum()), "gated_needed_turning": int(truth[gated].sum()), "model_gate": MODEL_GATE,
        "threshold": threshold, "precision": chosen["precision"] if chosen else None,
        "recall": chosen["recall"] if chosen else None, "steps": steps,
        "auc": bc.auc(out_of_sample, truth),
        "weights": dict(zip(NAMES, [round(float(w), 3) for w in head.w])),
    }


def save(models_dir: Path, head: bc.BlurHead, meta: dict, cameras: Cameras) -> None:
    head.save(models_dir / FILE)
    (models_dir / META).write_text(json.dumps({**meta, "cameras": cameras.counts, "base_rate": cameras.base_rate}, indent=2))


def load(models_dir: Path) -> tuple[bc.BlurHead, dict, Cameras] | None:
    try:
        meta = json.loads((models_dir / META).read_text())
        head = bc.BlurHead.load(models_dir / FILE)
    except (FileNotFoundError, ValueError, KeyError):
        return None
    return head, meta, Cameras(meta.get("cameras", {}), meta.get("base_rate", 0.05))


def read_meta(models_dir: Path) -> dict:
    try:
        return json.loads((models_dir / META).read_text())
    except (FileNotFoundError, ValueError):
        return {}
