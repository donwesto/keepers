"""The training center: one section per model (rotation, blur, faces, keywords), each
with the same parts:

- status: how many examples it learned from, how accurate it is on examples it
  didn't train on, its version, and its earlier versions (with a way back);
- a queue of the photos (or faces) where it is least sure -- the answers that teach it
  the most -- answered with single keys;
- retraining: on "Retrain now", or automatically after config.auto_retrain_after new
  answers when the user switched that on (off by default). The
  rotation and blur jobs replace a model only when the new one is at least as good.

Answers are stored by content hash (tag_decisions, faces), so they survive rescans and
metadata edits. Nothing here touches a photo: "rotate right" records that the photo
needs turning and lists it under "Needs rotation"; turning it stays the user's own,
confirmed action.
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
import threading

import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import content_models, content_search, face_labels, face_models, keywords, model_switches, rotation_model
from app.config import AppConfig
from app.db.crud import photo_in_library
from app.db.models import Face, Person, Photo, TagDecision
from app.db.session import session_scope
from app.scanner import blur_job, face_grouping, face_job, model_history, rotation_evidence, rotation_job
from app.scanner import faces as fd
from app.scanner import rotation_classifier as rc
from app.scanner.content_job import library_shas
from app.scanner.thumbnails import thumbnail_path_for
from app.tag_decisions import set_blur_verdict

QUEUE_SIZE = 60
FACES_PER_ROUND = 50  # suggested faces per person to check in one go
ROTATION_ANSWERS = {"fine": None, "right": 90, "180": 180, "left": 270}  # degrees clockwise to fix


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _photo_card(photo: Photo) -> dict:
    version = photo.sha256[:16] if photo.sha256 else ""
    return {
        "photo_id": photo.id,
        "filename": photo.filename,
        "directory": photo.directory,
        "thumbnail_url": f"/api/photos/{photo.id}/thumbnail?v={version}",
        "preview_url": f"/api/photos/{photo.id}/preview?v={version}",
        "full_url": f"/api/photos/{photo.id}/full?v={version}",  # full resolution, for zooming in
        "width": photo.width,
        "height": photo.height,
    }


def _versions(config: AppConfig, name: str, current: int | None) -> list[dict]:
    """Every kept version, newest first, with what it was measured at when trained."""
    recorded = {e.get("version"): e for e in model_history.read(config.models_dir, name)}
    kept = {int(m.group(1)) for p in config.models_dir.glob(f"{name}_v*.npz")
            if (m := re.fullmatch(rf"{name}_v(\d+)\.npz", p.name))}
    return [{**recorded.get(v, {}), "version": v, "current": v == current, "kept": v in kept}
            for v in sorted(kept | {v for v in recorded if v is not None}, reverse=True)]


# --- rotation ---------------------------------------------------------------------------

_rotation_cache: dict = {}  # (head mtime, photo count) -> {sha: probabilities}


def _rotation_probabilities(config: AppConfig, shas: list[str]) -> dict[str, np.ndarray]:
    head_path = config.models_dir / rotation_job.HEAD_FILE
    if not head_path.exists():
        return {}
    key = (head_path.stat().st_mtime, len(shas))
    if _rotation_cache.get("key") != key:
        head = rc.RotationHead.load(head_path)
        features = {s: f for s in shas if (f := rc.load_features(config.rotation_features_dir, s)) is not None}
        order = list(features)
        probs = rc.predict(head, np.stack([features[s] for s in order])) if order else np.empty((0, 4))
        _rotation_cache.update(key=key, probs=dict(zip(order, probs)))
    return _rotation_cache["probs"]


def rotation_status(config: AppConfig, session: Session, scope) -> dict:
    meta = rotation_job._read_meta(config)
    dismissed, accepted, _ = rotation_job._rotation_decisions()
    answers = len(dismissed) + len(accepted)
    evidence = rotation_evidence.read_meta(config.models_dir)
    if evidence.get("precision") is not None:  # what counts: how often a "Needs rotation" tag is right
        accuracy, note = evidence["precision"], (
            f"of the photos it tags really need turning, measured on {evidence['answers']:,} of your answers it didn't "
            f"learn from; it finds {round((evidence.get('recall') or 0) * 100)}% of the turned ones")
    else:
        accuracy, note = None, ("not tagging yet: " + (evidence.get("note") or "it can't reach "
                                f"{round(rotation_evidence.TARGET_PRECISION * 100)}% right yet, so it asks here instead")) if evidence else ""
    return {
        "ready": rotation_model.is_ready(config),
        "trained": bool(meta),
        "examples": {"assumed upright": meta.get("training_photos"), "your answers": answers},
        "accuracy": accuracy,
        "accuracy_note": note,
        "version": meta.get("version"),
        "trained_at": meta.get("trained_at"),
        "new_answers": max(0, answers - rotation_job.trained_decisions(meta)),
        "versions": _versions(config, "rotation_head", meta.get("version")),
        "job": rotation_job.rotation_controller.status(),
    }


_queue_features: dict = {}


def rotation_queue(config: AppConfig, session: Session, scope, min_confidence: float) -> list[dict]:
    """Photos that may need turning, the likeliest first (by the rotation model weighed
    with faces and the camera, see rotation_evidence), from min_confidence up, without
    photos the user already answered."""
    dismissed, accepted, _ = rotation_job._rotation_decisions()
    answered = dismissed | {s for s, _d in accepted}
    photos = session.execute(
        select(Photo).where(Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None), photo_in_library(scope))
    ).scalars().all()
    by_sha = {}
    for p in photos:
        if p.sha256 not in answered:
            by_sha.setdefault(p.sha256, p)
    head_path = config.models_dir / rotation_job.HEAD_FILE
    if not head_path.exists():
        return []
    key = (head_path.stat().st_mtime, len(by_sha))
    if _queue_features.get("key") != key:  # ~20k small files: read once, not on every refresh
        _queue_features.update(key=key, features={
            s: f for s in by_sha if (f := rc.load_features(config.rotation_features_dir, s)) is not None})
    features = {s: f for s, f in _queue_features["features"].items() if s in by_sha}
    rows = [(by_sha[s].id, s, by_sha[s].directory, None) for s in features]
    results = rotation_job.evaluate(config, rows, features, rc.RotationHead.load(head_path))
    items = sorted(((likely, sha, way, why) for (_id, sha, _d, _s), (_tag, likely, way, why) in zip(rows, results)
                    if likely >= min_confidence), reverse=True)
    return [{**_photo_card(by_sha[sha]), "suggested": way, "confidence": round(likely, 3), "reason": why}
            for likely, sha, way, why in items[:QUEUE_SIZE]]


def rotation_answer(session: Session, photo_id: int, answer: str, confidence: float | None) -> dict:
    if answer not in ROTATION_ANSWERS:
        raise ValueError(f"answer must be one of {sorted(ROTATION_ANSWERS)}")
    photo = session.get(Photo, photo_id)
    if photo is None or not photo.sha256:
        raise LookupError("No such photo")
    before = {"suggested_rotation": photo.suggested_rotation, "rotation_confidence": photo.rotation_confidence}
    degrees = ROTATION_ANSWERS[answer]
    decision = TagDecision(kind="rotation", decision="dismissed" if degrees is None else "judged",
                           sha256=photo.sha256, photo_id=photo.id,
                           signal=json.dumps({"degrees": degrees, "source": "training", "confidence": confidence}))
    session.add(decision)
    # A photo that needs turning shows up under "Needs rotation", for the user to turn.
    photo.suggested_rotation, photo.rotation_confidence = degrees, (1.0 if degrees else None)
    session.flush()
    return {"decision_id": decision.id, "photo_id": photo.id, "before": before}


# --- blur ---------------------------------------------------------------------------------

def why_target(meta: dict) -> str:
    """Why the blur check learns what it learns (any blur or bad blur), in words."""
    choice = meta.get("target_choice") or {}
    if meta.get("target") == "bad":
        return (f"learns bad blur: it ranks your bad-blur photos better that way "
                f"(AUC {choice.get('auc_learning_bad', 0):.2f} vs {choice.get('auc_learning_any', 0):.2f} learning any blur)")
    if choice.get("bad_verdicts", 0) < choice.get("needed", 30):
        return (f"learns any blur until you have {choice.get('needed', 30)} bad-blur verdicts "
                f"(now {choice.get('bad_verdicts', 0)})")
    return (f"learns any blur: it ranks your bad-blur photos better that way "
            f"(AUC {choice.get('auc_learning_any', 0):.2f} vs {choice.get('auc_learning_bad', 0):.2f} learning bad blur only)")


def _filter_step(meta: dict, threshold: float) -> dict | None:
    """The bad-blur filter's measured precision/recall at this threshold (nearest step)."""
    steps = meta.get("filter") or []
    return min(steps, key=lambda s: abs(s["threshold"] - threshold)) if steps else None


def blur_status(config: AppConfig, session: Session, scope) -> dict:
    meta = blur_job.read_meta(config) or {}
    counts = dict(session.execute(
        select(Photo.blur_verdict, func.count()).where(Photo.blur_verdict.is_not(None)).group_by(Photo.blur_verdict)
    ).all())
    judged = sum(counts.values())
    threshold = config.bad_blur_threshold
    step = _filter_step(meta, threshold)
    learning_bad = meta.get("target") == "bad"
    trained_on = meta.get("verdicts_total", (meta.get("judged_sharp") or 0) + (meta.get("judged_blurry") or 0))
    if step and step["precision"] is not None:
        accuracy = step["precision"]
        note = (f"of the photos the bad-blur filter flags (from {round(threshold * 100)}%) really are "
                f"{'badly blurred' if learning_bad else 'blurry'}; it finds {round((step['recall'] or 0) * 100)}% of them"
                + f". It {why_target(meta)}")
    else:
        accuracy, note = (meta.get("learned") or {}).get("accuracy"), "cross-validated on your verdicts"
    return {
        "ready": rotation_model.is_ready(config),
        "trained": bool(meta),
        "examples": {"sharp": counts.get("SHARP", 0), "soft, kept": counts.get("SOFT", 0),
                     "bad blur": counts.get("BAD", 0), "“blurry”, not sorted yet": counts.get("BLURRY", 0)},
        "accuracy": accuracy,
        "accuracy_note": note,
        "threshold": threshold,
        "filter": meta.get("filter") or [],
        "target": meta.get("target", "blurry"),
        "unsorted": counts.get("BLURRY", 0),
        "version": meta.get("version"),
        "trained_at": meta.get("trained_at"),
        "new_answers": max(0, judged - trained_on),
        "versions": _versions(config, "blur_head", meta.get("version")),
        "job": blur_job.blur_controller.status(),
    }


BLUR_MODES = ("find", "unsure", "recheck")


def blur_queue(config: AppConfig, session: Session, scope, mode: str = "find") -> list[dict]:
    """find: the most likely bad blur first (unjudged); unsure: around the filter's
    threshold; recheck: the earlier "blurry" verdicts, to sort into soft or bad."""
    base = select(Photo).where(photo_in_library(scope), Photo.blur_probability.is_not(None))
    if mode == "recheck":
        stmt = base.where(Photo.blur_verdict == "BLURRY").order_by(Photo.blur_probability.desc(), Photo.id)
    elif mode == "unsure":
        stmt = base.where(Photo.blur_verdict.is_(None)).order_by(
            func.abs(Photo.blur_probability - config.bad_blur_threshold), Photo.id)
    elif mode == "find":
        stmt = base.where(Photo.blur_verdict.is_(None)).order_by(Photo.blur_probability.desc(), Photo.id)
    else:
        raise ValueError(f"mode must be one of {BLUR_MODES}")
    photos = session.execute(stmt.limit(QUEUE_SIZE)).scalars().all()
    return [{**_photo_card(p), "probability": p.blur_probability, "verdict": p.blur_verdict} for p in photos]


BLUR_ANSWERS = {"sharp": "SHARP", "soft": "SOFT", "bad": "BAD"}


def blur_answer(session: Session, photo_id: int, answer: str) -> dict:
    """Records the verdict only. Bad blur doesn't mark a photo for deletion: the "Bad
    blur" collection lists those photos, and deleting them stays the user's choice."""
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise LookupError("No such photo")
    if answer not in BLUR_ANSWERS:
        raise ValueError(f"answer must be one of {sorted(BLUR_ANSWERS)}")
    before = {"verdict": photo.blur_verdict}
    set_blur_verdict(session, photo, BLUR_ANSWERS[answer], source="training")
    return {"photo_id": photo.id, "before": before}


def set_bad_blur_threshold(config: AppConfig, session: Session, scope, value: float) -> dict:
    from app.api.routes_photos import bad_blur_clause  # the same rule as the "Bad blur" collection

    config.bad_blur_threshold = round(min(0.95, max(0.5, value)), 2)
    config.save()
    flagged = session.execute(select(func.count()).select_from(Photo).where(
        photo_in_library(scope), bad_blur_clause(config.bad_blur_threshold))).scalar_one()
    return {"threshold": config.bad_blur_threshold, "flagged_in_library": flagged}


# --- faces ----------------------------------------------------------------------------------

_faces_answers_since = {"count": 0}


def _faces_evaluation(session: Session, sample: int = 1500) -> dict:
    """How well a face is named from the others: every confirmed face (a sample) is
    matched against all other confirmed faces, as if it were new."""
    rows = session.execute(
        select(Face.id, Face.descriptor, Face.person_id).join(Person, Face.person_id == Person.id)
        .where(Face.person_source == "user", Face.descriptor.is_not(None), Person.ignored.is_not(True))
    ).all()
    counts = {}
    for r in rows:
        counts[r.person_id] = counts.get(r.person_id, 0) + 1
    rows = [r for r in rows if counts[r.person_id] >= 2]
    if len(rows) < 4:
        return {"precision": None, "coverage": None, "tested": 0}
    x = np.stack([fd.descriptor_from(r.descriptor) for r in rows])
    people = np.array([r.person_id for r in rows])
    members = [np.nonzero(people == p)[0] for p in np.unique(people)]
    picked = np.random.default_rng(0).permutation(len(rows))[:sample]
    named, correct = 0, 0
    top = face_grouping.MATCH_TOP
    for start in range(0, len(picked), 256):
        idx = picked[start:start + 256]
        sims = x[idx] @ x.T
        sims[np.arange(len(idx)), idx] = -np.inf  # never itself
        scores = np.full((len(idx), len(members)), -2.0)
        for col, own in enumerate(members):  # mean of the best `top` similarities per person
            k = min(top, len(own))
            best_k = -np.sort(-sims[:, own], axis=1)[:, :k]
            # Its own person has one face fewer (itself is left out, sorted last).
            counts = np.where(people[idx] == people[own[0]], min(top, len(own) - 1), k)
            totals = np.where(np.isinf(best_k), 0.0, best_k).sum(axis=1)
            scores[:, col] = np.where(counts > 0, totals / np.maximum(counts, 1), -2.0)
        order = np.argsort(-scores, axis=1)
        best = scores[np.arange(len(idx)), order[:, 0]]
        second = scores[np.arange(len(idx)), order[:, 1]] if len(members) > 1 else np.full(len(idx), -2.0)
        sure = (best >= face_grouping.MATCH_THRESHOLD) & (best - second >= face_grouping.MATCH_MARGIN)
        guessed = np.array([people[m[0]] for m in (members[c] for c in order[:, 0])])
        named += int(sure.sum())
        correct += int((sure & (guessed == people[idx])).sum())
    return {"precision": round(correct / named, 4) if named else None,
            "coverage": round(named / len(picked), 4), "tested": int(len(picked))}


def faces_status(config: AppConfig, session: Session, scope) -> dict:
    history = model_history.read(config.models_dir, "faces")
    if not history and face_models.is_ready(config):  # first visit: measure what there is
        entry = {"version": 1, "trained_at": _now(), **_faces_evaluation(session)}
        if entry["tested"]:
            model_history.record(config.models_dir, "faces", entry)
            history = [entry]
    last = history[-1] if history else {}
    confirmed = session.execute(select(func.count()).select_from(Face).where(Face.person_source == "user")).scalar_one()
    pending = session.execute(select(func.count()).select_from(Face).where(Face.person_source == "auto")).scalar_one()
    return {
        "ready": face_models.is_ready(config),
        "trained": bool(last),
        "examples": {"confirmed faces": confirmed, "suggestions to check": pending},
        "accuracy": last.get("precision"),
        "accuracy_note": (f"of names it suggests are right, tested on {last.get('tested')} of your faces it didn't see"
                          f"; it names {round((last.get('coverage') or 0) * 100)}% of them" if last else ""),
        "version": last.get("version"),
        "trained_at": last.get("trained_at"),
        "new_answers": _faces_answers_since["count"],
        "versions": [{**e, "kept": False, "current": e is last} for e in reversed(history)],
        "rollback_note": "Faces learn straight from your answers; to go back, take an answer back (Z) or correct a face.",
        "job": {"state": "IDLE"},
    }


def faces_retrain(config: AppConfig, session: Session, scope) -> dict:
    """Matches and groups the faces again with all answers, then measures the result."""
    face_job.regroup(session, scope)
    history = model_history.read(config.models_dir, "faces")
    entry = {"version": (history[-1]["version"] + 1) if history else 1, "trained_at": _now(),
             **_faces_evaluation(session)}
    config.models_dir.mkdir(parents=True, exist_ok=True)
    model_history.record(config.models_dir, "faces", entry)
    _faces_answers_since["count"] = 0
    return entry


def faces_people(session: Session, scope) -> dict:
    """The people with suggestions to check, favorites first, and how many are named."""
    listed = face_labels.people(session, scope)
    to_check = [p for p in listed if p["suggested_faces"]]
    return {"people": sorted(to_check, key=lambda p: (not p["favorite"], -p["suggested_faces"], p["name"].lower())),
            "named": len(listed)}


def faces_queue(session: Session, scope, person_id: int) -> dict:
    data = face_labels.person_faces(session, scope, person_id, limit=FACES_PER_ROUND)
    # What they look like: their biggest confirmed faces, also from outside the library.
    references = session.execute(
        select(Face.id).where(Face.person_id == person_id, Face.person_source == "user")
        .order_by(Face.size_px.desc()).limit(6)
    ).scalars().all()
    return {"person": data["person"], "suggested_total": data["suggested_total"],
            "references": [{"id": i, "crop_url": f"/api/faces/{i}/crop"} for i in references],
            "items": data["suggested"]}


UNSURE_FROM = 0.42  # unsure faces: the closest person is at least this similar


def faces_unsure(session: Session, scope, limit: int = FACES_PER_ROUND) -> dict:
    """Unnamed faces without a suggestion that still look somewhat like someone: just
    under the suggestion threshold, or about as much like two people. Each comes with
    its one or two closest people, the likeliest faces first."""
    present = select(Photo.sha256).where(photo_in_library(scope))
    named = session.execute(
        select(Face.descriptor, Face.person_id).join(Person, Person.id == Face.person_id)
        .where(Face.person_source == "user", Face.descriptor.is_not(None))
    ).all()
    ignored = set(session.execute(select(Person.id).where(Person.ignored.is_(True))).scalars())
    open_faces = [f for f in session.execute(
        select(Face).where(Face.person_id.is_(None), Face.descriptor.is_not(None), Face.sha256.in_(present))
    ).scalars() if face_job.comparable(f.size_px, f.score, f.sharpness)]
    if not named or not open_faces:
        return {"total": 0, "items": []}
    ranked = face_grouping.ranked_people(
        np.stack([fd.descriptor_from(f.descriptor) for f in open_faces]),
        np.stack([fd.descriptor_from(d) for d, _ in named]), np.array([p for _, p in named], int),
        [set(json.loads(f.rejected or "[]")) for f in open_faces],
    )
    found = []
    for face, people in zip(open_faces, ranked):
        # Looking most like someone the user ignored: a stranger, not worth asking about.
        if not people or people[0][0] in ignored or people[0][1] < UNSURE_FROM:
            continue
        found.append((face, [(p, sc) for p, sc in people if p not in ignored and sc >= UNSURE_FROM]))
    found.sort(key=lambda fp: -fp[1][0][1])
    names = dict(session.execute(select(Person.id, Person.name)).all())
    photo_ids = dict(session.execute(
        select(Photo.sha256, func.min(Photo.id)).where(photo_in_library(scope)).group_by(Photo.sha256)
    ).all())
    refs: dict[int, list[dict]] = {}

    def references(person_id: int) -> list[dict]:
        if person_id not in refs:
            ids = session.execute(
                select(Face.id).where(Face.person_id == person_id, Face.person_source == "user")
                .order_by(Face.size_px.desc()).limit(4)
            ).scalars().all()
            refs[person_id] = [{"id": i, "crop_url": f"/api/faces/{i}/crop"} for i in ids]
        return refs[person_id]

    items = [{
        "id": face.id, "crop_url": f"/api/faces/{face.id}/crop", "photo_id": photo_ids.get(face.sha256),
        "box": [round(face.x, 4), round(face.y, 4), round(face.w, 4), round(face.h, 4)],
        "candidates": [{"id": p, "name": names.get(p, "?"), "score": round(sc, 4), "references": references(p)}
                       for p, sc in people],
    } for face, people in found[:limit]]
    return {"total": len(found), "items": items}


def faces_answer(session: Session, face_id: int, person_id: int | None, answer: str,
                 not_people: list[int] | None = None) -> dict:
    """yes: it's person_id. no: it isn't person_id, nor any of not_people."""
    face = session.get(Face, face_id)
    if face is None:
        raise LookupError("No such face")
    before = {"person_id": face.person_id, "person_source": face.person_source,
              "match_score": face.match_score, "rejected": face.rejected}
    if answer == "yes" and person_id is not None:
        face.person_id, face.person_source, face.match_score = person_id, "user", None
    elif answer == "no":
        wrong = {p for p in [person_id, *(not_people or [])] if p is not None}
        if not wrong:
            raise ValueError("Say who it isn't")
        face.rejected = json.dumps(sorted(set(json.loads(face.rejected or "[]")) | wrong))
        if face.person_id in wrong:
            face.person_id, face.person_source, face.match_score = None, None, None
    else:
        raise ValueError("answer must be yes or no")
    _faces_answers_since["count"] += 1
    return {"face_id": face.id, "before": before}


def faces_undo(session: Session, face_id: int, before: dict) -> None:
    face = session.get(Face, face_id)
    if face is not None:
        for field in ("person_id", "person_source", "match_score", "rejected"):
            setattr(face, field, before.get(field))
        _faces_answers_since["count"] = max(0, _faces_answers_since["count"] - 1)


# --- keywords -------------------------------------------------------------------------------

_keyword_training = threading.Lock()


def keywords_status(config: AppConfig, session: Session, scope) -> dict:
    meta = keywords.read_meta(config)
    total = sum(len(v) for v in keywords.answers(session).values())
    return {
        "ready": content_models.is_ready(config),
        "trained": bool(meta),
        "examples": {"your answers": total, "keywords with a model": meta.get("keywords_trained")},
        "accuracy": meta.get("accuracy"),
        "accuracy_note": (f"cross-validated on your answers; the plain search gets {round(meta['search_accuracy'] * 100)}% on them"
                          if meta.get("search_accuracy") is not None else "cross-validated on your answers"),
        "version": meta.get("version"),
        "trained_at": meta.get("trained_at"),
        "new_answers": max(0, total - meta.get("answers", 0)),
        "versions": _versions(config, keywords.HEADS_NAME, meta.get("version")),
        "job": {"state": "RUNNING"} if _keyword_training.locked() else {"state": "IDLE"},
    }


def keywords_list(config: AppConfig, session: Session) -> list[dict]:
    given = keywords.answers(session)
    meta = keywords.read_meta(config).get("keywords", {})
    return [{"key": k.key, "label": k.de, "en": k.en,
             "yes": sum(given.get(k.key, {}).values()), "no": len(given.get(k.key, {})) - sum(given.get(k.key, {}).values()),
             "accuracy": meta.get(k.key, {}).get("accuracy")} for k in keywords.VOCABULARY]


def keywords_queue(config: AppConfig, session: Session, scope, key: str) -> list[dict]:
    """Photos where the keyword's model (or the plain search) is least sure."""
    library = library_shas(scope)
    given = keywords.answers(session, key).get(key, {})
    order, probability, scores, own_model = keywords.predictions(config, key, library)
    if own_model:
        doubt = np.abs(probability - 0.5)
    elif len(scores):  # around the plain search's cut-off, from both sides
        cut = scores[probability > 0].min() if probability.any() else content_search.MIN_SCORE
        doubt = np.abs(scores - cut)
    else:
        doubt = scores
    picked = [i for i in np.argsort(doubt) if order[i] not in given][:QUEUE_SIZE]
    photos = {}
    for p in session.execute(select(Photo).where(Photo.sha256.in_([order[i] for i in picked]), photo_in_library(scope))).scalars():
        photos.setdefault(p.sha256, p)
    return [{**_photo_card(photos[order[i]]), "score": round(float(scores[i]), 4),
             "probability": round(float(probability[i]), 3)} for i in picked if order[i] in photos]


def keywords_retrain(config: AppConfig) -> None:
    def run():
        if not _keyword_training.acquire(blocking=False):
            return
        try:
            with session_scope() as session:
                keywords.train(config, session)
        finally:
            _keyword_training.release()
    threading.Thread(target=run, daemon=True).start()


# --- shared: retraining and going back --------------------------------------------------------

def retrain(config: AppConfig, session: Session, scope, model: str, forced: bool = True) -> None:
    if not model_switches.enabled(config, model):
        if forced:
            raise model_switches.ModelOff(model)
        return  # automatic retraining leaves a model that is off alone
    if model == "rotation":
        if not rotation_job.rotation_controller.is_running():
            rotation_job.rotation_controller.start(config, scope, retrain=forced)
    elif model == "blur":
        if not blur_job.blur_controller.is_running():
            blur_job.blur_controller.start(config, scope, retrain=forced)
    elif model == "faces":
        faces_retrain(config, session, scope)
    elif model == "keywords":
        keywords_retrain(config)
    else:
        raise ValueError(f"Unknown model {model!r}")


def retrain_if_due(config: AppConfig, session: Session, scope, model: str, status: dict) -> bool:
    """After an answer: retrain once config.auto_retrain_after new answers have come in
    (never when automatic retraining is off)."""
    after = config.auto_retrain_after
    if after <= 0 or status["new_answers"] < after or status["job"].get("state") == "RUNNING":
        return False
    retrain(config, session, scope, model, forced=False)
    return True


def roll_back(config: AppConfig, session: Session, scope, model: str, version: int) -> None:
    """Goes back to a kept version; it counts as trained on today's answers, so the next
    automatic training waits for the chosen number of new ones."""
    if model == "keywords":
        keywords.roll_back(config, session, version)
        return
    if model not in ("rotation", "blur"):
        raise ValueError("This model can't be rolled back")
    name = "rotation_head" if model == "rotation" else "blur_head"
    source = config.models_dir / f"{name}_v{version}.npz"
    if not source.exists():
        raise LookupError(f"Version {version} isn't kept any more")
    entry = next((e for e in model_history.read(config.models_dir, name) if e.get("version") == version), {})
    if model == "rotation":
        if rotation_job.rotation_controller.is_running():
            raise RuntimeError("The rotation check is running; try again when it's done")
        dismissed, accepted, _ = rotation_job._rotation_decisions()
        meta = {**entry, "version": version, "decisions": len(dismissed) + len(accepted),
                "photos": len(rotation_job._library_rows(scope, config.thumbnails_dir))}
        shutil.copyfile(source, config.models_dir / rotation_job.HEAD_FILE)
        meta_file, controller = rotation_job.META_FILE, rotation_job.rotation_controller
    else:
        if blur_job.blur_controller.is_running():
            raise RuntimeError("The blur check is running; try again when it's done")
        inputs = blur_job.DETAIL_CROPS if config.blur_detail_crops else blur_job.THUMBNAIL
        if entry.get("inputs", blur_job.THUMBNAIL) != inputs:
            raise ValueError("That version looked at different parts of the photos (detail crops on/off); switch that back first")
        _library, judged = blur_job._rows(scope)
        judged = [r for r in judged if thumbnail_path_for(config.thumbnails_dir, r[1]).exists()]
        meta = {**entry, "version": version, "verdict_key": blur_job._verdict_key(judged), "inputs": inputs}
        shutil.copyfile(source, config.models_dir / blur_job.HEAD_FILE)
        meta_file, controller = blur_job.META_FILE, blur_job.blur_controller
    meta["rolled_back_at"] = _now()
    (config.models_dir / meta_file).write_text(json.dumps(meta, indent=2))
    controller.start(config, scope)  # new suggestions / probabilities from the old version


def undo(session: Session, model: str, token: dict) -> None:
    """Takes an answer back (the token the answer returned)."""
    if model == "rotation":
        session.execute(delete(TagDecision).where(TagDecision.id == token["decision_id"], TagDecision.kind == "rotation"))
        photo = session.get(Photo, token["photo_id"])
        if photo is not None:
            photo.suggested_rotation = token["before"]["suggested_rotation"]
            photo.rotation_confidence = token["before"]["rotation_confidence"]
    elif model == "blur":
        photo = session.get(Photo, token["photo_id"])
        if photo is not None:
            before = token["before"]
            if isinstance(before, dict):
                set_blur_verdict(session, photo, before["verdict"], source="training")
            else:  # an answer from before the verdict was kept in a dict
                set_blur_verdict(session, photo, before)
    elif model == "faces":
        faces_undo(session, token["face_id"], token["before"])
    elif model == "keywords":
        session.execute(delete(TagDecision).where(TagDecision.id == token["decision_id"], TagDecision.kind == keywords.KIND))
    else:
        raise ValueError(f"Unknown model {model!r}")


# --- performance details: metrics and the thresholds behind suggestions -------------------------
#
# A metric: {"label", "value", "format": "percent"|"count"|"number"|"text", "note"}.

def _metric(label: str, value, fmt: str = "percent", note: str = "") -> dict:
    return {"label": label, "value": value, "format": fmt, "note": note}


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _rotation_probabilities_for(config: AppConfig, shas: list[str]) -> dict[str, np.ndarray]:
    head_path = config.models_dir / rotation_job.HEAD_FILE
    if not head_path.exists():
        return {}
    features = {s: f for s in shas if (f := rc.load_features(config.rotation_features_dir, s)) is not None}
    order = list(features)
    if not order:
        return {}
    return dict(zip(order, rc.predict(rc.RotationHead.load(head_path), np.stack([features[s] for s in order]))))


def rotation_details(config: AppConfig, session: Session, scope) -> dict:
    meta = rotation_job._read_meta(config)
    dismissed, accepted, _ = rotation_job._rotation_decisions()
    answers = {sha: 0 for sha in dismissed}
    answers.update(dict(accepted))  # degrees the photo needed turning (0 = fine)
    probs = _rotation_probabilities_for(config, list(answers))
    agree = suggested = suggested_right = needs = found = false_alarms = 0
    for sha, p in probs.items():
        truth = answers[sha]
        agree += rc.fix_cw_degrees(int(np.argmax(p))) == truth
        s = rc.suggest(p, config.rotation_threshold, config.rotation_threshold_180)
        if s.degrees is not None:
            suggested += 1
            suggested_right += s.degrees == truth
            false_alarms += truth == 0
        if truth:
            needs += 1
            found += s.degrees == truth
    library = photo_in_library(scope)
    open_suggestions = session.execute(select(func.count()).select_from(Photo).where(
        library, Photo.suggested_rotation.is_not(None), Photo.rotation_confidence < 1)).scalar_one()
    yours = session.execute(select(func.count()).select_from(Photo).where(
        library, Photo.suggested_rotation.is_not(None), Photo.rotation_confidence >= 1)).scalar_one()
    evidence = rotation_evidence.read_meta(config.models_dir)
    weights = evidence.get("weights") or {}
    evidence_metrics = [
        _metric("Its tags that are right", evidence.get("precision"),
                note=(f"“Needs rotation” from {round(evidence['threshold'] * 100)}% sure, measured on your answers it didn't learn from "
                      f"(target {round(rotation_evidence.TARGET_PRECISION * 100)}%)") if evidence.get("threshold") is not None
                else "nothing is tagged until it can be this right; " + (evidence.get("note") or "answer more in the queue below")),
        _metric("Turned photos it finds", evidence.get("recall"), note="among the photos you said need turning"),
        _metric("What it weighs", ", ".join(f"{k.replace('_', ' ')} {v:+.1f}" for k, v in weights.items()) or "–", "text",
                "learned from your answers: faces the right way up speak against turning, faces found only turned and "
                "cameras you often had to correct speak for it"),
    ] if evidence else []
    return {
        "metrics": [
            *evidence_metrics,
            _metric("Model alone: accuracy on unseen folders", meta.get("validation_accuracy"),
                    note=f"{meta.get('validation_photos', 0):,} photos in folders it didn't train on, each tried in 4 orientations"),
            _metric("Agrees with your answers", _ratio(agree, len(probs)),
                    note=f"{len(probs)} photos you answered (it learned from them too, so this is optimistic)"),
            _metric("Model alone: its suggestions that were right", _ratio(suggested_right, suggested),
                    note=f"{suggested_right} of the {suggested} answered photos it would suggest turning"),
            _metric("Turned photos it finds", _ratio(found, needs),
                    note=f"{found} of the {needs} photos you said need turning"),
            _metric("Upright photos it wants to turn", false_alarms, "count", "among your “fine” answers"),
            _metric("Suggestions in the library now", open_suggestions, "count",
                    f"plus {yours} you marked yourself (Needs rotation)"),
            _metric("Trained on", meta.get("training_photos"), "count",
                    f"photos assumed upright (x4 orientations) + {meta.get('decisions', 0)} answers, weighted 5x"),
            *([_metric("Last retraining", "not used", "text",
                       f"{meta['last_attempt']['at'].replace('T', ' ')}: the new model got {meta['last_attempt']['accuracy'] * 100:.1f}% "
                       f"on unseen folders, the one in use {meta['last_attempt']['accuracy_in_use'] * 100:.1f}% — so it kept the one in use")]
              if meta.get("last_attempt") and meta["last_attempt"]["at"] >= (meta.get("trained_at") or "") else []),
        ],
        "thresholds": [
            _metric("Suggest a quarter turn from", config.rotation_threshold, note="how sure it must be to suggest turning left or right"),
            _metric("Suggest upside down from", config.rotation_threshold_180, note="upside-down is rare, so it must be surer"),
            _metric("Training center asks from", 0.6, note="default of the “Show from” slider (yours is saved in the browser)"),
            _metric("Retrains after", config.auto_retrain_after or "–", "count",
                    (f"new answers, or when the library grew by {round(rotation_job.RETRAIN_AFTER_GROWTH * 100)}%"
                     if config.auto_retrain_after else
                     f"automatic retraining is off (it still retrains when the library grew by "
                     f"{round(rotation_job.RETRAIN_AFTER_GROWTH * 100)}%); use Retrain now")),
            _metric("Replaces the model only if", f"≤ {rotation_job.MIN_ACCURACY_MARGIN * 100:.1f} points worse", "text",
                    "a retrained model's accuracy on unseen folders, compared with the one in use"),
        ],
    }


def blur_details(config: AppConfig, session: Session, scope) -> dict:
    from app.api.routes_photos import bad_blur_clause

    meta = blur_job.read_meta(config) or {}
    learned = meta.get("learned") or {}
    threshold = config.bad_blur_threshold
    step = _filter_step(meta, threshold) or {}
    learning_bad = meta.get("target") == "bad"
    what = "badly blurred" if learning_bad else "blurry"
    library = photo_in_library(scope)

    def flagged_in_library(t: float) -> int:
        return session.execute(select(func.count()).select_from(Photo).where(library, bad_blur_clause(t))).scalar_one()

    typical, hard = meta.get("typical"), meta.get("hard")
    metrics = [
        _metric("Filter precision", step.get("precision"),
                note=f"of the photos it flags from {round(threshold * 100)}%, how many you judged {what} (on verdicts it didn't train on)"),
        _metric("Bad blur it finds", step.get("recall"), note=f"of all photos you judged {what}"),
        _metric("Flagged in the library now", flagged_in_library(threshold), "count", "the “Bad blur” collection on the photos page"),
        _metric("Learns", "bad blur vs sharp + soft" if learning_bad else "any blur vs sharp", "text",
                why_target(meta)),
    ]
    if typical:
        metrics.append(_metric("Accuracy, typical photos", typical["accuracy"], note=f"{typical['verdicts']} verdicts from the grid"))
    if hard:
        metrics.append(_metric("Accuracy, hard cases", hard["accuracy"], note=f"{hard['verdicts']} answers in the training center"))
    metrics.append(_metric("Looks at", "detail crops + thumbnail" if meta.get("inputs") == blur_job.DETAIL_CROPS else "thumbnail",
                           "text", "switch on the photos page (Detail crops for the blur check)"))
    rows = [[f"{round(s['threshold'] * 100)}%{'  ← in use' if s is step else ''}", s["flagged"], s["precision"], s["recall"],
             flagged_in_library(s["threshold"])] for s in meta.get("filter") or []]
    return {
        "metrics": metrics,
        "thresholds": [
            _metric("Bad-blur filter from", threshold, note="set with the slider above; the table below shows the trade-off"),
            _metric("Needs at least", blur_job.MIN_PER_KIND, "count", "verdicts of each kind to train"),
            _metric("Retrains after", config.auto_retrain_after or "–", "count",
                    "new verdicts" if config.auto_retrain_after else "automatic retraining is off; use Retrain now"),
            _metric("Sets quality labels", "yes" if config.blur_check == "learned" else "no (old texture check does)", "text",
                    "chosen in “Blur accuracy…” on the photos page"),
        ],
        "table": {"columns": ["Filter from", "Your verdicts flagged", "Precision", "Bad blur found", "Library photos flagged"],
                  "formats": ["text", "count", "percent", "percent", "count"], "rows": rows} if rows else None,
    }


def faces_details(config: AppConfig, session: Session, scope) -> dict:
    history = model_history.read(config.models_dir, "faces")
    last = history[-1] if history else {}

    def count(*where) -> int:
        return session.execute(select(func.count()).select_from(Face).where(*where)).scalar_one()

    people = session.execute(select(func.count()).select_from(Person).where(Person.ignored.is_not(True))).scalar_one()
    return {
        "metrics": [
            _metric("Names it suggests that are right", last.get("precision"),
                    note=f"each of {last.get('tested', 0):,} confirmed faces named from the others as if new"),
            _metric("Faces it can name", last.get("coverage"), note="of those, how many it is sure enough to name at all"),
            _metric("Confirmed faces", count(Face.person_source == "user"), "count", f"of {people} people"),
            _metric("Suggestions waiting", count(Face.person_source == "auto"), "count", "to check here (Y / N)"),
            _metric("Unnamed groups", face_labels.group_count(session, scope), "count",
                    f"of {face_labels.MIN_GROUP_SIZE}+ faces, in Name faces"),
            _metric("Ignored faces", count(Face.person_id.in_(select(Person.id).where(Person.ignored.is_(True))))
                    , "count", "never offered again"),
        ],
        "thresholds": [
            _metric("Suggest a name from", face_grouping.MATCH_THRESHOLD, "number",
                    f"mean similarity of its {face_grouping.MATCH_TOP} closest faces of that person (0 = unrelated, 1 = identical)"),
            _metric("… and ahead of the next person by", face_grouping.MATCH_MARGIN, "number", "otherwise it stays unnamed"),
            _metric("Group look-alikes from", face_grouping.GROUP_THRESHOLD, "number", "average similarity within a group"),
            _metric("Compares faces from", face_job.MIN_COMPARE_PX, "count",
                    f"pixels, {round(face_job.MIN_COMPARE_SCORE * 100)}% detector certainty and sharpness "
                    f"{face_job.MIN_COMPARE_SHARPNESS:g}; smaller or blurrier ones only count as faces"),
            _metric("Finds a face from", fd.SCORE_THRESHOLD, "percent", "detector certainty"),
        ],
    }


def keywords_details(config: AppConfig, session: Session, scope) -> dict:
    meta = keywords.read_meta(config)
    stats = meta.get("keywords", {})
    rows = []
    for k in keywords.VOCABULARY:
        s = stats.get(k.key)
        if s:
            rows.append([f"{k.de} ({k.en})", s.get("yes", 0), s.get("no", 0), s.get("accuracy"), s.get("search_accuracy")])
    return {
        "metrics": [
            _metric("Accuracy with its own models", meta.get("accuracy"),
                    note=f"cross-validated on your answers, over {meta.get('keywords_trained', 0)} keywords with a model"),
            _metric("Plain search on the same answers", meta.get("search_accuracy"), note="before learning from you"),
            _metric("Your answers", sum(len(v) for v in keywords.answers(session).values()), "count"),
        ],
        "thresholds": [
            _metric("Own model says yes from", 0.5, note="P(shows it), once a keyword has a model"),
            _metric("A keyword gets its own model at", keywords.KEYWORD_MIN_EACH, "count", "yes and as many no answers"),
            _metric("Plain search: above the photo's baseline by", content_search.MIN_SCORE, "number",
                    "how much better the words fit this photo than everyday words do"),
            _metric("… and standing out by", content_search.MIN_STANDOUT, "number",
                    f"standard deviations from the library (else the photos within {content_search.NEAR_TOP} of the best)"),
        ],
        "table": {"columns": ["Keyword", "Yes", "No", "Own model", "Plain search"],
                  "formats": ["text", "count", "count", "percent", "percent"], "rows": rows} if rows else None,
    }


DETAILS = {"rotation": rotation_details, "blur": blur_details, "faces": faces_details, "keywords": keywords_details}
