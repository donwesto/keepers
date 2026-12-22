"""Background job: check the library's photos for ones that need rotating.

Runs on the cached thumbnails (no reads from the photo drive), offline, after every
scan or when the user clicks "Check rotation". Steps:

1. Features: describe each new photo once (cached per content hash).
2. Training (only when worthwhile): the user's assumed-upright photos, each in four
   orientations, plus their rotation decisions (weighted higher). A retrained model
   replaces the current one only if it is at least as accurate on held-out folders.
3. Suggestions: write Photo.suggested_rotation / rotation_confidence for the library,
   never re-suggesting a photo whose suggestion the user removed.

Like all of app/scanner it only writes database fields and its own cache/model files;
it never touches a photo.
"""

from __future__ import annotations

import datetime
import json
import logging
import random
import threading
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np
from sqlalchemy import select

from app import face_models, rotation_model
from app import model_switches
from app.config import AppConfig
from app.db.crud import photo_in_library
from app.db.models import Face, FaceScan, Photo, RotationAudit, TagDecision
from app.db.session import session_scope
from app.scanner import model_history
from app.scanner import rotation_classifier as rc
from app.scanner import rotation_evidence as re_
from app.scanner.metadata import camera_of
from app.scanner.thumbnails import thumbnail_path_for

logger = logging.getLogger("keepers.app")

HEAD_FILE = "rotation_head.npz"
META_FILE = "rotation_head.json"
DECISION_WEIGHT = 5.0  # one decision by the user counts like five assumed-upright photos
MAX_TRAIN_PHOTOS = 5000  # x4 orientations; keeps retraining to seconds
RETRAIN_AFTER_GROWTH = 0.2  # library grew by 20% since the last training
VALIDATION_SHARE = 0.15
MIN_ACCURACY_MARGIN = 0.005  # a new model may be at most this much worse than the old one
WRITE_BATCH = 500
EVIDENCE_FOLDS = 5  # rotation models trained without a fifth of the answers' folders each


class RotationController:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict = {"state": "IDLE"}

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        return dict(self._status)

    def start(self, config: AppConfig, scope_roots: list[str], retrain: bool = False,
              folder: str | None = None) -> None:
        with self._lock:
            if self.is_running():
                raise RuntimeError("Rotation checking is already running")
            model_switches.require(config, "rotation")
            if not rotation_model.is_ready(config):
                raise RuntimeError("The rotation model isn't installed yet")
            self._status = {"state": "RUNNING", "phase": "Preparing", "processed": 0, "total": 0}
            self._thread = threading.Thread(target=self._run, args=(config, scope_roots, retrain, folder), daemon=True)
            self._thread.start()

    def _progress(self, phase: str, processed: int, total: int) -> None:
        self._status.update(phase=phase, processed=processed, total=total)

    def _run(self, config: AppConfig, scope_roots: list[str], retrain: bool, folder: str | None = None) -> None:
        try:
            summary = run_rotation_check(config, scope_roots, retrain=retrain, progress=self._progress, folder=folder)
            self._status = {"state": "DONE", **summary}
        except Exception as exc:  # noqa: BLE001 - reported in the UI, never crashes the app
            logger.exception("Rotation check failed")
            self._status = {"state": "ERROR", "message": str(exc)}


rotation_controller = RotationController()


# --- the job itself (synchronous; the controller runs it in a thread) ------------------

def _library_rows(scope_roots: list[str] | None, thumbnails_dir: Path) -> list[tuple]:
    with session_scope() as session:
        rows = session.execute(
            select(Photo.id, Photo.sha256, Photo.directory, Photo.suggested_rotation).where(
                Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None), photo_in_library(scope_roots)
            )
        ).all()
    return [r for r in rows if thumbnail_path_for(thumbnails_dir, r[1]).exists()]


def _rotation_decisions() -> tuple[set[str], list[tuple[str, int]], dict[str, int]]:
    """(hashes the user said are fine as they are, [(hash, degrees) the user applied or
    said it needs], {hash: degrees} said in the training center). For "fine" and the
    training center's answers the latest one per picture counts."""
    with session_scope() as session:
        rows = session.execute(
            select(TagDecision.sha256, TagDecision.decision, TagDecision.signal)
            .where(TagDecision.kind == "rotation").order_by(TagDecision.id)
        ).all()
    latest: dict[str, tuple[str, int | None]] = {}
    accepted = []
    for sha, decision, signal in rows:
        degrees = json.loads(signal).get("degrees") if signal else None
        if decision in ("dismissed", "judged"):
            latest[sha] = (decision, degrees)
        elif decision == "accepted" and degrees in (90, 180, 270):
            accepted.append((sha, degrees))
    dismissed = {sha for sha, (decision, _) in latest.items() if decision == "dismissed"}
    judged = {sha: d for sha, (decision, d) in latest.items() if decision == "judged" and d in (90, 180, 270)}
    return dismissed, accepted + list(judged.items()), judged


def _ensure_features(config: AppConfig, shas: list[str], progress) -> dict[str, np.ndarray]:
    features: dict[str, np.ndarray] = {}
    missing = []
    for sha in shas:
        views = rc.load_features(config.rotation_features_dir, sha)
        if views is None:
            missing.append(sha)
        else:
            features[sha] = views
    featurizer = rc.featurizer_for(str(rotation_model.model_path(config))) if missing else None
    for i, sha in enumerate(missing):
        img = cv2.imread(str(thumbnail_path_for(config.thumbnails_dir, sha)))
        if img is not None:
            views = featurizer.views(img)
            rc.save_features(config.rotation_features_dir, sha, views)
            features[sha] = views
        if i % 25 == 0 or i == len(missing) - 1:
            progress("Analyzing new photos", i + 1, len(missing))
    return features


def _read_meta(config: AppConfig) -> dict:
    try:
        return json.loads((config.models_dir / META_FILE).read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _should_retrain(meta: dict, has_head: bool, n_photos: int, n_decisions: int, forced: bool,
                    after_decisions: int = 0) -> bool:
    if forced or not has_head:
        return True
    # Counted from the last training, also one whose model wasn't good enough to use.
    # (only when the user switched automatic retraining on: after_decisions = 0 means off)
    if after_decisions and n_decisions - trained_decisions(meta) >= after_decisions:
        return True
    return n_photos > max(meta.get("photos", 0), meta.get("last_attempt", {}).get("photos", 0)) * (1 + RETRAIN_AFTER_GROWTH)


def trained_decisions(meta: dict) -> int:
    """How many of the user's decisions the last training (used or not) saw."""
    return max(meta.get("decisions", 0), meta.get("last_attempt", {}).get("decisions", 0))


def _training_set(rows, features, dismissed, accepted):
    """Assumed-upright photos (minus ones with an open suggestion) split by folder into
    training/validation, plus the user's decisions as extra-weighted training examples."""
    open_suggestion = {sha for _id, sha, _dir, suggested in rows if suggested is not None and sha not in dismissed}
    by_folder = defaultdict(list)
    for _id, sha, directory, _s in rows:
        if sha in features and sha not in open_suggestion:
            by_folder[directory].append(sha)
    folders = sorted(by_folder)
    random.Random(7).shuffle(folders)
    cut = max(1, int(len(folders) * (1 - VALIDATION_SHARE))) if len(folders) > 1 else len(folders)
    train_shas = [s for f in folders[:cut] for s in by_folder[f]]
    val_shas = [s for f in folders[cut:] for s in by_folder[f]]
    random.Random(8).shuffle(train_shas)
    train_shas = train_shas[:MAX_TRAIN_PHOTOS]

    xs, ys, ws = [], [], []
    for sha in train_shas:  # view j of an upright photo is at state j
        xs.append(features[sha]); ys.append(np.arange(4)); ws.append(np.ones(4))
    for sha in dismissed:  # "it's fine as it is": confirmed upright
        if sha in features:
            xs.append(features[sha]); ys.append(np.arange(4)); ws.append(np.full(4, DECISION_WEIGHT))
    for sha, degrees in accepted:  # was at state k, so view j is at (k + j) % 4
        if sha in features:
            k = rc.state_for_fix(degrees)
            xs.append(features[sha]); ys.append((k + np.arange(4)) % 4); ws.append(np.full(4, DECISION_WEIGHT))
    if not xs:
        return None, None, None, np.empty((0, 4, 1)), 0
    validation = np.stack([features[s] for s in val_shas]) if val_shas else np.empty((0, 4, xs[0].shape[-1]))
    return (np.concatenate(xs), np.concatenate(ys).astype(int), np.concatenate(ws),
            validation, len(train_shas))


def run_rotation_check(config: AppConfig, scope_roots: list[str] | None, retrain: bool = False,
                       progress=lambda phase, done, total: None, folder: str | None = None) -> dict:
    """Checks the library, retraining when due. With `folder` (an event being cleaned
    up): only that folder's photos, with the model as it is -- unless there is none yet."""
    rows = _library_rows(scope_roots, config.thumbnails_dir)
    dismissed, accepted, judged = _rotation_decisions()
    head_path = config.models_dir / HEAD_FILE
    if folder is not None and head_path.exists() and not retrain:
        base = folder.rstrip("/")
        rows = [r for r in rows if r[2] == base or r[2].startswith(base + "/")]
        accepted = []  # only needed for training
    shas = list(dict.fromkeys([r[1] for r in rows] + [sha for sha, _deg in accepted]))
    # Accepted decisions are about the photo BEFORE it was turned; its old thumbnail
    # is often still cached, which makes it a genuine sideways training example.
    shas = [s for s in shas if thumbnail_path_for(config.thumbnails_dir, s).exists()]
    features = _ensure_features(config, shas, progress)

    meta = _read_meta(config)
    head = rc.RotationHead.load(head_path) if head_path.exists() else None
    n_decisions = len(dismissed) + len(accepted)
    retrained = False
    if (folder is None or head is None or retrain) and _should_retrain(
            meta, head is not None, len(rows), n_decisions, retrain, config.auto_retrain_after):
        progress("Training on your photos", 0, 1)
        x, y, w, validation, n_train = _training_set(rows, features, dismissed, accepted)
        if x is not None:
            candidate = rc.RotationHead.train(x, y, w)
            new_acc = rc.accuracy_on_views(candidate, validation)
            old_acc = rc.accuracy_on_views(head, validation) if head is not None else -1.0
            if head is None or new_acc >= old_acc - MIN_ACCURACY_MARGIN:
                version = meta.get("version", 0) + 1
                candidate.save(head_path)
                candidate.save(config.models_dir / f"rotation_head_v{version}.npz")  # keep history
                meta = {
                    "version": version,
                    "trained_at": datetime.datetime.now().isoformat(timespec="seconds"),
                    "photos": len(rows),
                    "decisions": n_decisions,
                    "training_photos": n_train,
                    "validation_photos": int(len(validation)),
                    "validation_accuracy": round(new_acc, 4),
                }
                (config.models_dir / META_FILE).write_text(json.dumps(meta, indent=2))
                model_history.record(config.models_dir, "rotation_head", meta)
                head, retrained = candidate, True
            else:
                logger.info("Rotation model not replaced: new %.3f < current %.3f on held-out folders", new_acc, old_acc)
                # Remembered, so the same answers don't trigger it again and the
                # training center can say why the model in use didn't change.
                meta["last_attempt"] = {
                    "at": datetime.datetime.now().isoformat(timespec="seconds"),
                    "decisions": n_decisions, "photos": len(rows),
                    "accuracy": round(new_acc, 4), "accuracy_in_use": round(old_acc, 4),
                }
                (config.models_dir / META_FILE).write_text(json.dumps(meta, indent=2))
        progress("Training on your photos", 1, 1)
    if head is None:
        raise RuntimeError("Not enough photos to train the rotation check yet")

    # --- what else speaks for or against turning: faces, the camera ----------------------
    _read_cameras(rows, progress)
    evidence_meta = _ensure_evidence(config, rows, features, head, meta, dismissed, accepted, folder is None or retrain, progress)

    # --- suggestions for the library (or the folder) ------------------------------------
    ids = [r for r in rows if r[1] in features]
    suggestions = write_suggestions(config, ids, features, head, dismissed, judged, progress)

    return {
        "checked": len(ids),
        "suggestions": sum(suggestions.values()),
        "by_degrees": dict(sorted(suggestions.items())),
        "retrained": retrained,
        "model_version": meta.get("version"),
        "validation_accuracy": meta.get("validation_accuracy"),
        "precision": evidence_meta.get("precision"),
        "threshold": evidence_meta.get("threshold"),
        "finished_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }


# --- evidence: faces, the camera, and the model weighed together (rotation_evidence) -------

def _read_cameras(rows, progress) -> None:
    """Fills Photo.camera for photos scanned before it was recorded, from the file's
    header (no image data is read). "?" when the file can't be read."""
    from PIL import Image  # noqa: PLC0415 - only needed for this one-off

    ids = [r[0] for r in rows]
    with session_scope() as session:
        todo = session.execute(select(Photo.id, Photo.path).where(Photo.id.in_(ids), Photo.camera.is_(None))).all()
    for start in range(0, len(todo), WRITE_BATCH):
        cameras = {}
        for photo_id, path in todo[start:start + WRITE_BATCH]:
            try:
                with Image.open(path) as image:
                    cameras[photo_id] = camera_of(image)
            except Exception:  # noqa: BLE001 - RAW formats Pillow can't open, a disconnected drive
                cameras[photo_id] = "?"
        with session_scope() as session:
            for photo_id, camera in cameras.items():
                photo = session.get(Photo, photo_id)
                if photo is not None:
                    photo.camera = camera
        progress("Reading camera models", min(start + WRITE_BATCH, len(todo)), len(todo))


def _faces(shas) -> dict[str, re_.Faces]:
    shas = list(set(shas))
    with session_scope() as session:
        rows = session.execute(
            select(Face.sha256, Face.turned, Face.score, Face.person_source).where(Face.sha256.in_(shas))).all()
        looked = session.execute(select(FaceScan.sha256).where(FaceScan.sha256.in_(shas))).scalars().all()
    return re_.faces_by_sha([*rows, *((sha, None, None, None) for sha in looked)])


def _answers(dismissed, accepted) -> list[tuple[str, bool, str, str | None]]:
    """The user's rotation answers as (hash, needed turning, folder, camera). An accepted
    suggestion's hash is the photo's before it was turned: found through the rotation log."""
    truth = {sha: False for sha in dismissed}
    truth.update({sha: True for sha, _degrees in accepted})
    with session_scope() as session:
        by_sha = {sha: (directory, camera) for sha, directory, camera in session.execute(
            select(Photo.sha256, Photo.directory, Photo.camera).where(Photo.sha256.in_(list(truth))))}
        for old, directory, camera in session.execute(
            select(RotationAudit.old_sha256, Photo.directory, Photo.camera).join(Photo, Photo.id == RotationAudit.photo_id)
            .where(RotationAudit.old_sha256.in_(list(truth)))
        ):
            by_sha.setdefault(old, (directory, camera))
    return [(sha, needed, *by_sha[sha]) for sha, needed in truth.items() if sha in by_sha]


def _fit_head(rows, features, dismissed, accepted, leave_out: set[str], folder_of: dict[str, str]) -> rc.RotationHead | None:
    """The rotation model as the check trains it, without these folders' photos and answers."""
    keep_rows = [r for r in rows if r[2] not in leave_out]
    x, y, w, _val, _n = _training_set(
        keep_rows, features, {s for s in dismissed if folder_of.get(s) not in leave_out},
        [(s, d) for s, d in accepted if folder_of.get(s) not in leave_out])
    return rc.RotationHead.train(x, y, w) if x is not None else None


def _ensure_evidence(config, rows, features, head, meta, dismissed, accepted, may_learn: bool, progress) -> dict:
    """Learns how to weigh the evidence when the answers or the model changed (not on a
    folder's check, which uses what was learned)."""
    current = re_.read_meta(config.models_dir)
    key = {"answers": len(dismissed) + len(accepted), "model_version": meta.get("version")}
    if not may_learn or current.get("key") == key:
        return current
    answers = [a for a in _answers(dismissed, accepted) if a[0] in features]
    faces_on = face_models.is_ready(config)
    if faces_on:  # see rotation_evidence: learn only where face search has looked
        looked = _faces([a[0] for a in answers])
        answers = [a for a in answers if looked.get(a[0], re_.Faces()).looked]
    truth = np.array([needed for _sha, needed, _f, _c in answers], bool)
    if truth.sum() < re_.MIN_POSITIVE or (~truth).sum() < re_.MIN_NEGATIVE:
        result = {"key": key, "threshold": None, "note": f"needs {re_.MIN_POSITIVE} photos you turned and {re_.MIN_NEGATIVE} you kept"}
        (config.models_dir / re_.META).write_text(json.dumps(result, indent=2))
        return result
    # The rotation model's own score for each answer, from a model that didn't see its folder.
    folders = sorted({folder for _s, _n, folder, _c in answers})
    random.Random(11).shuffle(folders)
    p_turn = np.zeros(len(answers))
    folder_of = {sha: folder for sha, _n, folder, _c in answers}
    for k in range(EVIDENCE_FOLDS):
        progress("Measuring how sure to be", k, EVIDENCE_FOLDS)
        held = set(folders[k::EVIDENCE_FOLDS])
        fold_head = _fit_head(rows, features, dismissed, accepted, held, folder_of)
        idx = [i for i, a in enumerate(answers) if a[2] in held]
        if fold_head is not None and idx:
            p_turn[idx] = 1 - rc.predict(fold_head, np.stack([features[answers[i][0]] for i in idx]))[:, 0]
    progress("Measuring how sure to be", EVIDENCE_FOLDS, EVIDENCE_FOLDS)
    cameras = re_.Cameras.from_answers([(camera, needed) for _s, needed, _f, camera in answers])
    faces = _faces([a[0] for a in answers])
    x = re_.features(p_turn, [faces.get(a[0], re_.Faces()) for a in answers], [a[3] for a in answers],
                     np.array([cameras.rate(a[3], leave_out=a[1]) for a in answers]))
    combiner, result = re_.learn(x, truth, p_turn >= re_.MODEL_GATE)
    result.update({"key": key, "faces_required": faces_on, "trained_at": datetime.datetime.now().isoformat(timespec="seconds"),
                   "target_precision": re_.TARGET_PRECISION})
    re_.save(config.models_dir, combiner, result, cameras)
    model_history.record(config.models_dir, "rotation_evidence", {k: v for k, v in result.items() if k != "steps"})
    return re_.read_meta(config.models_dir)


def evaluate(config, ids, features, head) -> list[tuple[int | None, float, int, str]]:
    """Per (id, sha, ...) row: (degrees to tag or None, how likely it needs turning,
    the way it would turn, why). With the evidence learned, a photo is tagged only
    above the threshold that reached the target precision on unseen answers -- none
    if no threshold did; with nothing learned yet (too few answers), the model's own
    threshold, but never against a face the right way up."""
    learned = re_.load(config.models_dir)
    meta = learned[1] if learned else {}
    threshold = meta.get("threshold")
    cameras = learned[2] if learned else re_.Cameras({}, 0.05)
    with session_scope() as session:
        camera_of_id = dict(session.execute(select(Photo.id, Photo.camera).where(Photo.id.in_([r[0] for r in ids]))).all())
    faces = _faces([r[1] for r in ids])
    out = []
    for start in range(0, len(ids), WRITE_BATCH):
        batch = ids[start:start + WRITE_BATCH]
        probs = rc.predict(head, np.stack([features[r[1]] for r in batch]))
        evidence = [faces.get(r[1], re_.Faces()) for r in batch]
        cams = [None if camera_of_id.get(r[0]) == "?" else camera_of_id.get(r[0]) for r in batch]
        combined = None
        if learned and "weights" in meta:
            x = re_.features(1 - probs[:, 0], evidence, cams, np.array([cameras.rate(c) for c in cams]))
            combined = learned[0].proba(x)
        for i, p in enumerate(probs):
            f = evidence[i]
            way = re_.direction(p, f)
            if combined is not None:
                likely = float(combined[i])
                considered = 1 - p[0] >= re_.MODEL_GATE and (f.looked or not meta.get("faces_required"))
                if not considered:
                    likely = min(likely, float(1 - p[0]))  # outside what was learned: no more than the model says
                tag = threshold is not None and considered and likely >= threshold
                if tag and way == 180 and not f.turned and p[2] < config.rotation_threshold_180:
                    tag = False  # upside down only on the model's word: only when it's very sure
            else:
                s = rc.suggest(p, config.rotation_threshold, config.rotation_threshold_180)
                likely, tag = float(1 - p[0]), s.degrees is not None and not f.upright
                way = s.degrees if s.degrees is not None else way
            out.append((way if tag else None, likely, way, re_.reason(float(1 - p[0]), f, cams[i], cameras)))
    return out


def write_suggestions(config, ids, features, head, dismissed, judged, progress=lambda *a: None) -> dict[int, int]:
    """Tags what evaluate() says needs turning. The user's answers always win."""
    suggestions = defaultdict(int)
    results = evaluate(config, ids, features, head)
    for start in range(0, len(ids), WRITE_BATCH):
        with session_scope() as session:
            for (photo_id, sha, _dir, _s), (degrees, likely, _way, why) in zip(
                    ids[start:start + WRITE_BATCH], results[start:start + WRITE_BATCH]):
                photo = session.get(Photo, photo_id)
                if photo is None:
                    continue
                if sha in judged:  # the user said how it needs turning (training center)
                    degrees, likely, why = judged[sha], 1.0, "you said so in the training center"
                elif sha in dismissed:
                    degrees = None  # the user said it's fine as it is
                photo.suggested_rotation = degrees
                photo.rotation_confidence = round(likely, 4) if degrees is not None else None
                photo.rotation_reason = why if degrees is not None else None
                if degrees is not None:
                    suggestions[degrees] += 1
        progress("Updating suggestions", min(start + WRITE_BATCH, len(ids)), len(ids))
    return suggestions


def update_suggestions(config: AppConfig, shas: list[str]) -> None:
    """Weighs the evidence again for these photos -- after face search has looked at
    them, say -- with the model and the combination as they are. Cheap: cached features."""
    head_path = config.models_dir / HEAD_FILE
    if not head_path.exists() or not shas:
        return
    head = rc.RotationHead.load(head_path)
    with session_scope() as session:
        rows = session.execute(select(Photo.id, Photo.sha256, Photo.directory, Photo.suggested_rotation)
                               .where(Photo.sha256.in_(list(set(shas))), Photo.scan_status == "ANALYZED")).all()
    features = {}
    for r in rows:
        views = rc.load_features(config.rotation_features_dir, r[1])
        if views is not None:
            features[r[1]] = views
    dismissed, _accepted, judged = _rotation_decisions()
    write_suggestions(config, [r for r in rows if r[1] in features], features, head, dismissed, judged)
