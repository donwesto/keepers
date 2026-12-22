"""Background job: the learned blur check (see blur_classifier for the model).

Steps, each resumable (results are stored as they come in):
1. Sharpness: measure the library's photos that don't have the current version of
   the sharpness measure yet -- from the original, decoded at reduced size.
   Only ever reads photos.
   With detail crops switched on (config.blur_detail_crops, see blur_crops), the
   same read also gives the crops, whose image features are cached.
2. Image features: the rotation check's cached MobileNet features (computed from
   thumbnails if missing; waits for a running rotation check instead of competing).
3. Training on the user's sharp/blurry verdicts, whenever they changed since the last
   model. Its accuracy is cross-validated and compared with the old texture check
   and the sharpness measure alone on the same verdicts.
4. P(blurry) for every library photo (Photo.blur_probability), and, if the user chose
   the learned check for labels, their blur score / BLUR reason / quality label.

Like all of app/scanner it only writes database fields and its own cache/model files;
it never touches a photo.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app import rotation_model
from app import model_switches
from app.config import AppConfig
from app.db.crud import photo_in_library, photo_is_present, recompute_effective_label
from app.db.models import Photo, QualityAnalysis, QualityReason, TagDecision
from app.db.session import session_scope
from app.scanner import blur_classifier as bc
from app.scanner import blur_crops, model_history
from app.scanner import rotation_classifier as rc
from app.scanner.blur_evaluation import new_blur_threshold
from app.scanner.image_io import open_image_reduced
from app.scanner.labeling import label_from_metrics
from app.scanner.quality_technical import SHARPNESS_VERSION, TechnicalMetrics, compute_sharpness
from app.scanner.rotation_job import _ensure_features, rotation_controller
from app.scanner.thumbnails import thumbnail_path_for

logger = logging.getLogger("keepers.app")

HEAD_FILE = "blur_head.npz"
META_FILE = "blur_head.json"
MIN_PER_KIND = 10  # verdicts of each kind needed before training means anything
MEASURE_THREADS = 4  # decoding releases the GIL; more mostly queues on the drive
WRITE_BATCH = 200


class BlurController:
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
                raise RuntimeError("The blur check is already running")
            model_switches.require(config, "blur")
            if not rotation_model.is_ready(config):
                raise RuntimeError("The blur check uses the image model of the rotation check: run Check rotation once first")
            self._status = {"state": "RUNNING", "phase": "Preparing", "processed": 0, "total": 0}
            self._thread = threading.Thread(target=self._run, args=(config, scope_roots, retrain, folder), daemon=True)
            self._thread.start()

    def _progress(self, phase: str, processed: int, total: int) -> None:
        self._status.update(phase=phase, processed=processed, total=total)

    def _run(self, config: AppConfig, scope_roots: list[str], retrain: bool, folder: str | None = None) -> None:
        try:
            summary = run_blur_check(config, scope_roots, retrain=retrain, progress=self._progress, folder=folder)
            self._status = {"state": "DONE", **summary}
        except Exception as exc:  # noqa: BLE001 - reported in the UI, never crashes the app
            logger.exception("Blur check failed")
            self._status = {"state": "ERROR", "message": str(exc)}


blur_controller = BlurController()


def read_meta(config: AppConfig) -> dict | None:
    try:
        return json.loads((config.models_dir / META_FILE).read_text())
    except (FileNotFoundError, ValueError):
        return None


def is_trained(config: AppConfig) -> bool:
    return (config.models_dir / HEAD_FILE).exists()


# --- step 1: sharpness (and detail crops) ----------------------------------------------

def _measure_one(config: AppConfig, sha: str, path: str, need_sharpness: bool, need_crops: bool):
    """(readable, sharpness, (detail crop, face crop) or None) from one read of the photo."""
    try:
        image = open_image_reduced(path, blur_crops.MAX_EDGE if need_crops else 2048)
        return (True, compute_sharpness(image) if need_sharpness else None,
                blur_crops.crops_of(image) if need_crops else None)
    except Exception as exc:  # noqa: BLE001 - unreadable now (drive gone, corrupt): try again next time
        logger.info("Couldn't measure %s: %s", path, exc)
        return False, None, None


def measure_missing(config: AppConfig, rows: list[tuple], crops: bool, progress) -> int:
    """Measures sharpness where the current version is missing and, with crops on,
    computes the detail-crop features where they aren't cached. rows: (id, sha, path, ...)."""
    with session_scope() as session:
        stale = {pid for (pid,) in session.execute(
            select(QualityAnalysis.photo_id).where(
                (QualityAnalysis.sharpness_version.is_(None)) | (QualityAnalysis.sharpness_version != SHARPNESS_VERSION)
            )
        )}
    todo = []
    for row in rows:
        need_crops = crops and not blur_crops.features_path(config.blur_crop_features_dir, row[1]).exists()
        if row[0] in stale or need_crops:
            todo.append((row[0], row[1], row[2], row[0] in stale, need_crops))
    if not todo:
        return 0
    featurizer = rc.featurizer_for(str(rotation_model.model_path(config))) if crops else None
    measured = 0
    phase = "Measuring sharpness and details" if crops else "Measuring sharpness"
    with ThreadPoolExecutor(MEASURE_THREADS) as pool:
        for start in range(0, len(todo), WRITE_BATCH):
            batch = todo[start:start + WRITE_BATCH]
            results = list(pool.map(lambda t: _measure_one(config, t[1], t[2], t[3], t[4]), batch))
            now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            with session_scope() as session:
                for (photo_id, sha, _path, need_sharpness, _c), (ok, value, crop_pair) in zip(batch, results):
                    if not ok:
                        continue
                    measured += 1
                    qa = session.get(QualityAnalysis, photo_id)
                    if need_sharpness and qa is not None:
                        qa.sharpness, qa.sharpness_measured_at, qa.sharpness_version = value, now, SHARPNESS_VERSION
                    if crop_pair is not None:  # the model runs here, on one thread: OpenCV's net isn't shared safely
                        detail, face = crop_pair
                        blur_crops.save_features(config.blur_crop_features_dir, sha, featurizer.embed(detail),
                                                 featurizer.embed(face) if face is not None else None)
            progress(phase, min(start + WRITE_BATCH, len(todo)), len(todo))
    return measured


# --- steps 3/4: training and predicting ---------------------------------------------------

def _rows(scope_roots: list[str] | None) -> tuple[list[tuple], list[tuple]]:
    """(library photos, judged photos anywhere), as
    (id, sha256, path, verdict, laplacian variance, brightness, contrast)."""
    columns = (Photo.id, Photo.sha256, Photo.path, Photo.blur_verdict, QualityAnalysis.blur_laplacian_variance,
               QualityAnalysis.mean_brightness, QualityAnalysis.contrast_stddev)
    with session_scope() as session:
        base = select(*columns).join(QualityAnalysis).where(Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None))
        library = session.execute(base.where(photo_in_library(scope_roots))).all()
        judged = session.execute(base.where(photo_is_present(), Photo.blur_verdict.is_not(None))).all()
    return [tuple(r) for r in library], [tuple(r) for r in judged]


def _sharpness_by_id(ids: list[int]) -> dict[int, float | None]:
    with session_scope() as session:
        rows = session.execute(
            select(QualityAnalysis.photo_id, QualityAnalysis.sharpness, QualityAnalysis.sharpness_version)
        ).all()
    wanted = set(ids)
    return {pid: (s if v == SHARPNESS_VERSION else None) for pid, s, v in rows if pid in wanted}


THUMBNAIL, DETAIL_CROPS = "thumbnail", "detail_crops"


def _image_part(inputs: str, sha: str, features: dict, crop_features: dict) -> np.ndarray | None:
    """What the image model saw: the upright thumbnail, or the detail crop and the face
    crop (NaN without a face; filled with the training mean)."""
    if inputs == THUMBNAIL:
        return features[sha][0] if sha in features else None
    crops = crop_features.get(sha)
    return crops.reshape(-1) if crops is not None else None


def _matrix(rows, inputs, features, crop_features, sharpness) -> tuple[np.ndarray, list[tuple]]:
    parts = [(r, _image_part(inputs, r[1], features, crop_features)) for r in rows]
    usable = [(r, part) for r, part in parts if part is not None]
    x = np.stack([
        bc.feature_vector(part, bc.measured_features(sharpness.get(r[0]), r[4], r[5], r[6])) for r, part in usable
    ]) if usable else np.empty((0, 0), np.float32)
    return x, [r for r, _ in usable]


def _counts(blurry: np.ndarray, said_blurry: np.ndarray) -> dict:
    sharp_total, blurry_total = int((~blurry).sum()), int(blurry.sum())
    return {
        "blurry_found": int((said_blurry & blurry).sum()), "blurry_total": blurry_total,
        "sharp_called_blurry": int((said_blurry & ~blurry).sum()), "sharp_total": sharp_total,
        "accuracy": float((said_blurry == blurry).mean()) if len(blurry) else None,
    }


def training_center_verdicts() -> set[str]:
    """Hashes whose current verdict was given in the training center. It asks about the
    photos the check is least sure of, so these are much harder than the photos judged
    in the grid -- the two are measured apart, or every new answer would make the check
    look worse."""
    with session_scope() as session:
        rows = session.execute(
            select(TagDecision.sha256, TagDecision.signal)
            .where(TagDecision.kind == "blur", TagDecision.decision.in_(("sharp", "blurry"))).order_by(TagDecision.id)
        ).all()
    latest = {sha: json.loads(signal or "{}").get("source") for sha, signal in rows}
    return {sha for sha, source in latest.items() if source == "training"}


def _group_counts(blurry: np.ndarray, out_of_sample: np.ndarray, mask: np.ndarray) -> dict | None:
    if not mask.any():
        return None
    return {**_counts(blurry[mask], out_of_sample[mask] >= 0.5), "auc": bc.auc(out_of_sample[mask], blurry[mask]),
            "verdicts": int(mask.sum())}


def _verdict_key(judged: list[tuple]) -> str:
    return hashlib.sha256(json.dumps(sorted((r[1], r[3]) for r in judged)).encode()).hexdigest()[:16]


# Bad-blur verdicts needed before learning bad blur is even tried. With only a handful
# (14 on the user's photos) the check flagged dozens of photos of which 1 in 20 was
# really bad; learning "any blur" stayed far more useful.
MIN_BAD_TO_LEARN_BAD = 30


def choose_target(x: np.ndarray, verdicts: np.ndarray) -> tuple[str, dict | None]:
    """("bad" or "blurry", the comparison behind it). "blurry": any blur (bad or the
    earlier unsorted verdicts) against sharp + soft. "bad": bad blur against sharp +
    soft, leaving the unsorted ones out. Bad is chosen only with MIN_BAD_TO_LEARN_BAD
    bad-blur verdicts AND when it ranks the user's bad-blur photos above their sharp and
    soft ones at least as well as learning any blur does -- both cross-validated on the
    same sorted verdicts."""
    n_bad = int((verdicts == "BAD").sum())
    if n_bad < MIN_BAD_TO_LEARN_BAD:
        return "blurry", {"bad_verdicts": n_bad, "needed": MIN_BAD_TO_LEARN_BAD}
    sorted_ = verdicts != "BLURRY"
    truth = verdicts[sorted_] == "BAD"
    any_blur = bc.cross_validate(x, np.isin(verdicts, ("BAD", "BLURRY")))[sorted_]
    bad_only = bc.cross_validate(x[sorted_], truth)
    choice = {"bad_verdicts": n_bad, "needed": MIN_BAD_TO_LEARN_BAD,
              "auc_learning_bad": bc.auc(bad_only, truth), "auc_learning_any": bc.auc(any_blur, truth)}
    better = (choice["auc_learning_bad"] or 0) >= (choice["auc_learning_any"] or 0)
    return ("bad" if better else "blurry"), choice


def is_positive(verdict: str, target: str) -> bool:
    return verdict == "BAD" if target == "bad" else verdict in ("BAD", "BLURRY")


FILTER_STEPS = tuple(round(0.5 + 0.05 * i, 2) for i in range(10))  # 0.50 ... 0.95


def filter_stats(probability: np.ndarray, positive: np.ndarray) -> list[dict]:
    """For each threshold: how many verdicts the filter flags, how many of those really
    are bad (precision) and how many of all bad ones it finds (recall). From
    cross-validated probabilities, so on photos the model didn't train on."""
    stats = []
    for step in FILTER_STEPS:
        flagged = probability >= step
        stats.append({"threshold": step, "flagged": int(flagged.sum()),
                      "precision": round(float(positive[flagged].mean()), 4) if flagged.any() else None,
                      "recall": round(float(positive[flagged].sum() / positive.sum()), 4) if positive.any() else None})
    return stats


def _train(config: AppConfig, judged, inputs, features, crop_features, sharpness,
           previous: dict | None) -> tuple[bc.BlurHead, dict]:
    verdict_key = _verdict_key(judged)  # over all verdicts, like the check for changes
    verdicts_total = len(judged)
    x, usable = _matrix(judged, inputs, features, crop_features, sharpness)
    target, target_choice = choose_target(x, np.array([r[3] for r in usable]))
    if target == "bad":  # the unsorted "blurry" verdicts mix bad and soft: left out
        keep = np.array([r[3] != "BLURRY" for r in usable])
        x, usable = x[keep], [r for r, k in zip(usable, keep) if k]
    blurry = np.array([is_positive(r[3], target) for r in usable], bool)
    if blurry.sum() < MIN_PER_KIND or (~blurry).sum() < MIN_PER_KIND:
        raise RuntimeError(
            f"Judge at least {MIN_PER_KIND} sharp and {MIN_PER_KIND} blurry photos first "
            f"(so far {int((~blurry).sum())} sharp, {int(blurry.sum())} blurry that could be read)."
        )
    out_of_sample = bc.cross_validate(x, blurry)
    head = bc.BlurHead.train(x, blurry)
    from_training = training_center_verdicts()
    hard = np.array([r[1] in from_training for r in usable])
    t = config.quality_thresholds
    texture_limit = t.blur_variance_poor + (t.blur_variance_good - t.blur_variance_poor) * t.component_flag_max / 100
    lap = np.array([np.inf if r[4] is None else r[4] for r in usable])
    measure = np.array([np.inf if sharpness.get(r[0]) is None else sharpness[r[0]] for r in usable])
    version = (previous or {}).get("version", 0) + 1
    meta = {
        "version": version,
        "trained_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "verdict_key": verdict_key,
        "verdicts_total": verdicts_total,  # incl. unsorted "blurry" ones it may leave out
        "inputs": inputs,
        "judged_sharp": int((~blurry).sum()),
        "judged_blurry": int(blurry.sum()),
        # "bad": P(badly blurred) against sharp + soft; "blurry": any blur (before there
        # were enough bad-blur verdicts).
        "target": target,
        "target_choice": target_choice,
        "filter": filter_stats(out_of_sample, blurry),
        # All three on the same verdicts; the learned one only on photos it didn't train on.
        "learned": {**_counts(blurry, out_of_sample >= 0.5), "auc": bc.auc(out_of_sample, blurry)},
        # The same, apart: photos judged in the grid (alike from version to version, so
        # comparable) and the training center's hard cases.
        "typical": _group_counts(blurry, out_of_sample, ~hard),
        "hard": _group_counts(blurry, out_of_sample, hard),
        "texture": {**_counts(blurry, lap < texture_limit), "auc": bc.auc(-lap, blurry)},
        "measure": {**_counts(blurry, measure < new_blur_threshold(t)), "auc": bc.auc(-measure, blurry)},
    }
    if inputs == DETAIL_CROPS:  # what the thumbnail alone gets on the same verdicts, for comparison
        x_thumb, _ = _matrix(usable, THUMBNAIL, features, crop_features, sharpness)
        if len(x_thumb) == len(usable):
            thumb = bc.cross_validate(x_thumb, blurry)
            meta["learned_thumbnail"] = {**_counts(blurry, thumb >= 0.5), "auc": bc.auc(thumb, blurry)}
    head.save(config.models_dir / HEAD_FILE)
    head.save(config.models_dir / f"blur_head_v{version}.npz")  # keep history
    (config.models_dir / META_FILE).write_text(json.dumps(meta, indent=2))
    model_history.record(config.models_dir, "blur_head", meta)
    return head, meta


def _metrics_of(qa: QualityAnalysis, photo: Photo) -> TechnicalMetrics:
    return TechnicalMetrics(
        width=photo.width or 0, height=photo.height or 0,
        blur_laplacian_variance=qa.blur_laplacian_variance or 0.0,
        dark_clip_pct=qa.dark_clip_pct or 0.0, bright_clip_pct=qa.bright_clip_pct or 0.0,
        mean_brightness=qa.mean_brightness or 0.0, contrast_stddev=qa.contrast_stddev or 0.0,
        sharpness=qa.sharpness if qa.sharpness_version == SHARPNESS_VERSION else None,
    )


def relabel(session: Session, config: AppConfig, photo_ids: list[int] | None = None) -> int:
    """Recomputes the automatic quality label of analyzed photos from their stored
    values, with the blur check the user chose. No file is read. Manual labels win
    as always (recompute_effective_label)."""
    stmt = (
        select(Photo).join(QualityAnalysis)
        .where(Photo.scan_status == "ANALYZED", QualityAnalysis.blur_laplacian_variance.is_not(None))
        .options(selectinload(Photo.quality_analysis), selectinload(Photo.manual_label), selectinload(Photo.reasons))
    )
    if photo_ids is None:
        chunks = [stmt]
    else:  # SQLite limits how many values one IN list may hold
        chunks = [stmt.where(Photo.id.in_(photo_ids[i:i + 900])) for i in range(0, len(photo_ids), 900)]
    changed = 0
    new_reasons: dict[int, list[str]] = {}
    for photo in (p for chunk in chunks for p in session.execute(chunk).scalars()):
        qa = photo.quality_analysis
        result = label_from_metrics(_metrics_of(qa, photo), config.quality_thresholds, config.blur_check, photo.blur_probability)
        old_reasons = sorted(r.reason for r in photo.reasons if r.source == "AUTOMATED")
        if (qa.quality_label, old_reasons) != (result.quality_label, sorted(result.reasons)):
            changed += 1
        qa.blur_score = result.blur_score
        qa.overall_quality_score = result.overall_quality_score
        qa.quality_label = result.quality_label
        qa.quality_reason = ",".join(result.reasons) if result.reasons else None
        if old_reasons != sorted(result.reasons):
            new_reasons[photo.id] = result.reasons
        recompute_effective_label(photo)
    # Reasons are replaced in bulk afterwards: one DELETE per chunk instead of one per photo.
    session.flush()
    ids = list(new_reasons)
    for i in range(0, len(ids), 900):
        session.execute(delete(QualityReason).where(
            QualityReason.photo_id.in_(ids[i:i + 900]), QualityReason.source == "AUTOMATED"
        ))
    session.add_all(QualityReason(photo_id=pid, reason=reason, source="AUTOMATED")
                    for pid, reasons in new_reasons.items() for reason in reasons)
    session.flush()
    session.expire_all()  # loaded reason lists are stale now
    return changed


def run_blur_check(config: AppConfig, scope_roots: list[str] | None, retrain: bool = False,
                   progress=lambda phase, done, total: None, folder: str | None = None) -> dict:
    """Measures and rates the library (retraining when the verdicts changed). With
    `folder` (an event being cleaned up), only that folder's photos are rated."""
    library, judged = _rows(scope_roots)
    if folder is not None:
        base = folder.rstrip("/") + "/"
        library = [r for r in library if r[2].startswith(base)]
    library = [r for r in library if thumbnail_path_for(config.thumbnails_dir, r[1]).exists()]
    judged = [r for r in judged if thumbnail_path_for(config.thumbnails_dir, r[1]).exists()]
    every = {r[0]: r for r in library + judged}

    inputs = DETAIL_CROPS if config.blur_detail_crops else THUMBNAIL
    measured = measure_missing(config, list(every.values()), config.blur_detail_crops, progress)

    while rotation_controller.is_running():  # it computes the same features; don't race it
        progress("Waiting for the rotation check", 0, 0)
        time.sleep(2)
    shas = list(dict.fromkeys(r[1] for r in every.values()))
    features = _ensure_features(config, shas, progress)
    crop_features = {}
    if inputs == DETAIL_CROPS:
        for sha in shas:
            crops = blur_crops.load_features(config.blur_crop_features_dir, sha)
            if crops is not None:
                crop_features[sha] = crops
    sharpness = _sharpness_by_id(list(every))

    meta = read_meta(config)
    head_path = config.models_dir / HEAD_FILE
    trained = False
    # New verdicts retrain the model only when automatic retraining is on; a change of
    # what it looks at (detail crops) always does, as the old model can't read it.
    stale = (((meta or {}).get("verdict_key") != _verdict_key(judged) and config.auto_retrain_after > 0)
             or (meta or {}).get("inputs", THUMBNAIL) != inputs)
    if retrain or not head_path.exists() or stale:
        progress("Training on your verdicts", 0, 1)
        head, meta = _train(config, judged, inputs, features, crop_features, sharpness, meta)
        trained = True
    else:
        head = bc.BlurHead.load(head_path)

    x, usable = _matrix(library, inputs, features, crop_features, sharpness)
    probabilities = head.proba(x) if len(usable) else np.empty(0)
    for start in range(0, len(usable), WRITE_BATCH):
        with session_scope() as session:
            for row, p in zip(usable[start:start + WRITE_BATCH], probabilities[start:start + WRITE_BATCH]):
                photo = session.get(Photo, row[0])
                if photo is not None:
                    photo.blur_probability = round(float(p), 4)
        progress("Updating photos", min(start + WRITE_BATCH, len(usable)), len(usable))

    relabeled = 0
    if config.blur_check == "learned":
        progress("Updating quality labels", 0, 1)
        with session_scope() as session:
            relabeled = relabel(session, config, [r[0] for r in usable])

    return {
        "checked": len(usable),
        "probably_blurry": int((probabilities >= 0.5).sum()),
        "measured": measured,
        "retrained": trained,
        "relabeled": relabeled,
        "model_version": meta.get("version"),
        "inputs": inputs,
        "finished_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
