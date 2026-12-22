"""Event clean-up: one folder (an event, e.g. "2012/Trip to Rome") from cataloguing to
deciding what to keep, in time order.

1. Catalogue: the folder is scanned into the database (nothing is edited).
2. Sort out blur: the photos by how wide their crispest edges are, to mark the hopeless
   ones before the slower steps spend time on them. Needs no model.
3. Checks: rotation, blur and faces for its photos (no faces in photos marked for deletion).
4. People: the event's faces without a confirmed name, in time order, each with the
   closest people as suggestions.
5. Moments: the photos in time order, cut into moments wherever more than `gap`
   seconds pass between two shots. Judging a photo within its moment keeps the event's
   context: the only photo of a moment is worth keeping even if it is a little soft.

Nothing here deletes anything; photos are only marked (review_mark), and deleting stays
the photos page's review-and-confirm flow.
"""

from __future__ import annotations

import json
import uuid
from collections import defaultdict

import numpy as np
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, selectinload

from app import face_labels, face_models, model_switches, rotation_model
from app.config import AppConfig
from app.db.crud import directory_within, photo_in_library
from app.db.models import Face, FaceScan, Person, Photo, QualityAnalysis
from app.scanner import blur_job, face_grouping, face_job
from app.scanner import faces as fd
from app.scanner.discovery import is_package
from app.scanner import rotation_classifier as rc
from app.scanner.quality_technical import EDGE_BLUR_VERSION

LIKELY_FROM = 0.5  # as sure as automatic name suggestions
MAYBE_FROM = 0.42  # as unsure faces in the training center; below: a rough guess
DEFAULT_GAP = 300  # seconds between two shots that start a new moment
EXPOSURE_REASONS = {"UNDEREXPOSED", "OVEREXPOSED", "LOW_CONTRAST"}


def _event_photos(scope, folder: str):
    return photo_in_library(scope) & directory_within(folder)


def _when(photo: Photo):
    return photo.capture_date or photo.filesystem_modified_date


# --- 1 + 2: where the folder stands ----------------------------------------------------------

def status(config: AppConfig, session: Session, scope, folder: str, bad_blur) -> dict:
    photos = session.execute(
        select(Photo.id, Photo.sha256, Photo.scan_status, Photo.capture_date, Photo.blur_probability,
               Photo.suggested_rotation, Photo.review_mark, Photo.face_count)
        .where(_event_photos(scope, folder))
    ).all()
    analyzed = [p for p in photos if p.scan_status == "ANALYZED" and p.sha256]
    shas = {p.sha256 for p in analyzed}
    # A photo marked for deletion is left out of the face steps (unless a copy of it isn't).
    face_shas = {p.sha256 for p in analyzed if p.review_mark != "DELETE"}
    face_scanned = set(session.execute(select(FaceScan.sha256).where(FaceScan.sha256.in_(face_shas))).scalars())
    faces = session.execute(
        select(Face.id, Face.person_source, Person.ignored, Face.size_px, Face.score, Face.sharpness)
        .outerjoin(Person, Person.id == Face.person_id).where(Face.sha256.in_(face_shas))
    ).all()
    edges_measured = session.execute(
        select(func.count()).select_from(Photo).join(QualityAnalysis).where(
            _event_photos(scope, folder), Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None),
            QualityAnalysis.edge_blur_version == EDGE_BLUR_VERSION)
    ).scalar_one()
    to_answer = [f for f in faces if f.person_source in (None, "auto") and not f.ignored]
    small = [f.id for f in to_answer if f.person_source is None and not face_job.comparable(f.size_px, f.score, f.sharpness)]
    bad = session.execute(select(func.count()).select_from(Photo).where(_event_photos(scope, folder), bad_blur)).scalar_one()
    return {
        "folder": folder,
        "photos": len(photos),
        "analyzed": len(analyzed),
        "errors": sum(p.scan_status == "ERROR" for p in photos),
        "without_date": sum(p.capture_date is None for p in photos),
        "rotation": {
            "ready": model_switches.enabled(config, "rotation") and rotation_model.is_ready(config),
            "off": not model_switches.enabled(config, "rotation"),
            "checked": sum(rc.feature_path(config.rotation_features_dir, s).exists() for s in shas),
            "needs_rotation": sum(p.suggested_rotation is not None for p in analyzed),
        },
        "blur": {
            "ready": model_switches.enabled(config, "blur") and blur_job.is_trained(config) and rotation_model.is_ready(config),
            "off": not model_switches.enabled(config, "blur"),
            "checked": sum(p.blur_probability is not None for p in analyzed),
            "bad_blur": bad,
        },
        "edge_blur": {"measured": edges_measured, "total": len(analyzed)},
        "faces": {
            "ready": model_switches.enabled(config, "faces") and face_models.is_ready(config),
            "off": not model_switches.enabled(config, "faces"),
            "total": len(face_shas),
            "checked": len(face_scanned),
            "faces": len(faces),
            "named": sum(f.person_source == "user" and not f.ignored for f in faces),
            "suggested": sum(f.person_source == "auto" and not f.ignored for f in faces),
            "unnamed": sum(f.person_source is None for f in faces),
            "to_answer": len(to_answer) - _count_small_unknown(session, small),  # as the People step lists them
        },
        "marked_delete": sum(p.review_mark == "DELETE" for p in photos),
        "marked_keep": sum(p.review_mark == "KEEP" for p in photos),
        "pictures": len(shas),
    }


def open_events(session: Session, scope, folder: str) -> dict:
    """What's still to clean up in `folder`: its photos without a decision (keep or
    delete; marking every photo is what going through an event does), by the folder
    right below `folder` they are in, or `folder` itself. Works from the marks, so it
    needs no record of its own: new photos are undecided, moved ones keep their mark."""
    base = folder.rstrip("/")
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for directory, marked, count in session.execute(
        select(Photo.directory, Photo.review_mark.is_not(None), func.count())
        .where(_event_photos(scope, folder)).group_by(Photo.directory, Photo.review_mark.is_not(None))
    ):
        below = directory[len(base) + 1:].split("/", 1)[0] if directory.startswith(base + "/") else ""
        entry = totals[f"{base}/{below}" if below else base]
        entry[1] += count
        if not marked:
            entry[0] += count
    still = [{"path": p, "photos": undecided, "total": total}
             # by name, which is by date for "2013_05_Spring_Fair"; loose photos last: opening
             # `folder` itself would take in all of its events
             for p, (undecided, total) in sorted(totals.items(), key=lambda kv: (kv[0] == base, kv[0])) if undecided]
    return {"photos": sum(f["photos"] for f in still), "folders": still, "done_folders": len(totals) - len(still)}


def keep_undecided(session: Session, scope, folder: str) -> list[int]:
    """Marks the event's undecided photos "keep"; returns which, to take it back."""
    photos = session.execute(select(Photo).where(_event_photos(scope, folder), Photo.review_mark.is_(None))).scalars().all()
    for photo in photos:
        photo.review_mark = "KEEP"
    return [p.id for p in photos]


def clear_marks(session: Session, photo_ids: list[int], only: str | None = None) -> None:
    """Takes these photos' marks away; with `only`, just the marks still saying that."""
    for start in range(0, len(photo_ids), 900):  # SQLite limits how many values one IN list may hold
        for photo in session.execute(select(Photo).where(Photo.id.in_(photo_ids[start:start + 900]))).scalars():
            if only is None or photo.review_mark == only:
                photo.review_mark = None


# --- 2: sorting out blur -----------------------------------------------------------------------

def blur_review(session: Session, scope, folder: str) -> dict:
    """The event's photos with what the checks say about their focus. Thresholds and which
    check counts are the page's: the sliders work on these values without asking again."""
    rows = session.execute(
        select(Photo, QualityAnalysis.edge_blur_px, QualityAnalysis.edge_shake_px, QualityAnalysis.edge_blur_version)
        .join(QualityAnalysis)
        .where(_event_photos(scope, folder), Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None))
    ).all()
    photos = []
    for photo, blur, shake, version in rows:
        measured = version == EDGE_BLUR_VERSION
        photos.append({
            "id": photo.id, "filename": photo.filename, "taken": _when(photo).isoformat() if _when(photo) else None,
            "thumbnail_url": f"/api/photos/{photo.id}/thumbnail", "preview_url": f"/api/photos/{photo.id}/preview",
            "measured": measured, "blur_px": blur if measured else None, "shake_px": shake if measured else None,
            "trained": photo.blur_probability, "verdict": photo.blur_verdict, "review_mark": photo.review_mark,
        })
    return {"photos": photos, "total": len(photos), "measured": sum(p["measured"] for p in photos)}


def mark_for_deletion(session: Session, photo_ids: list[int]) -> list[int]:
    """Marks those without a mark yet, so a "keep" is never overruled by a list; returns
    which it marked, to take it back."""
    marked = []
    for start in range(0, len(photo_ids), 900):  # SQLite limits how many values one IN list may hold
        for photo in session.execute(select(Photo).where(
            Photo.id.in_(photo_ids[start:start + 900]), Photo.review_mark.is_(None)
        )).scalars():
            photo.review_mark = "DELETE"
            marked.append(photo.id)
    return marked


# --- 4: who is in it --------------------------------------------------------------------------

def faces_to_answer(session: Session, scope, folder: str, show_small: bool = False) -> dict:
    """The event's faces without a confirmed name (suggested or unnamed, not ignored, not
    "not a face"), sorted out for answering: per person the faces that are probably them
    (see _bucket), and the unknown ones in the order the photos were taken. Every face
    also carries the three closest saved people, labelled by how sure, and those nobody
    is sure about a "lookalike" number: the same number for faces of probably the same
    person, grouped within this event (on confirmed faces: 97.6% in the right group).

    Unknown faces that are too small, uncertain or blurred to compare (mostly people in
    the background) are left out, of the look-alikes too, unless show_small; "small" has
    their ids either way. One that looks like somebody is offered like any other."""
    photo_of = {}
    for photo in session.execute(select(Photo).where(
        _event_photos(scope, folder), Photo.sha256.is_not(None), Photo.review_mark.is_distinct_from("DELETE")
    )).scalars():
        if photo.sha256 not in photo_of or photo.id < photo_of[photo.sha256].id:
            photo_of[photo.sha256] = photo
    rows = session.execute(
        select(Face, Person.name, Person.ignored).outerjoin(Person, Person.id == Face.person_id)
        .where(Face.sha256.in_(list(photo_of)), Face.person_source.is_(None) | (Face.person_source == "auto"))
    ).all()
    rows = [(f, name) for f, name, ignored in rows if not ignored]
    rows.sort(key=lambda r: (_when(photo_of[r[0].sha256]) is None, _when(photo_of[r[0].sha256]) or 0,
                             photo_of[r[0].sha256].filename, r[0].number))
    people = _people_photos(session, [r[0] for r in rows])
    ranked = _rank(session, [r[0] for r in rows])
    names = dict(session.execute(select(Person.id, Person.name)).all())
    ignored = set(session.execute(select(Person.id).where(Person.ignored.is_(True))).scalars())
    favorites = set(session.execute(select(Person.id).where(Person.favorite.is_(True))).scalars())
    groups: dict[int, dict] = {}
    unknown = []
    small = []
    open_faces = []  # those nobody's sure about: grouped into look-alikes below
    for (face, name), close in zip(rows, ranked):
        bucket = _bucket(face, close, ignored)
        if bucket == "unknown" and not face_job.comparable(face.size_px, face.score, face.sharpness):
            small.append(face.id)
            if not show_small:
                continue
        photo = photo_of[face.sha256]
        candidates = [{"id": p, "name": names.get(p, "?"), "score": round(s, 4), "sure": _sure(s)}
                      for p, s in close if p not in ignored]
        suggested = ({"id": face.person_id, "name": name, "score": face.match_score, "sure": "suggested"}
                     if face.person_source == "auto" else None)
        if suggested:  # the suggestion leads, whatever else it looks like
            candidates = [suggested] + [c for c in candidates if c["id"] != face.person_id]
        item = {
            "id": face.id, "crop_url": f"/api/faces/{face.id}/crop", "photo_id": photo.id,
            "thumbnail_url": f"/api/photos/{photo.id}/thumbnail",
            "box": [round(face.x, 4), round(face.y, 4), round(face.w, 4), round(face.h, 4)],
            "taken": _when(photo).isoformat() if _when(photo) else None, "filename": photo.filename,
            "candidates": candidates[:3], "with": people.get(face.sha256, []),
        }
        if bucket != "suggested" and face.descriptor is not None:
            open_faces.append((item, face.descriptor))
        if bucket == "unknown":
            unknown.append(item)
            continue
        person = face.person_id if face.person_source == "auto" else close[0][0]
        group = groups.setdefault(person, {"person": {"id": person, "name": names.get(person, "?"), "favorite": person in favorites},
                                           "suggested": [], "maybe": []})
        group[bucket].append(item)
    if open_faces:
        labels = face_grouping.group_faces(np.stack([fd.descriptor_from(d) for _i, d in open_faces]))
        for (item, _d), label in zip(open_faces, labels):
            item["lookalike"] = int(label)
    for person, group in groups.items():
        for part in ("suggested", "maybe"):
            group[part].sort(key=lambda i: -(i["candidates"][0].get("score") or 0))
        group["references"] = [{"id": i, "crop_url": f"/api/faces/{i}/crop"} for i in session.execute(
            select(Face.id).where(Face.person_id == person, Face.person_source == "user")
            .order_by(Face.size_px.desc()).limit(6)).scalars()]
    ordered = sorted(groups.values(), key=lambda g: (-len(g["suggested"]), -len(g["maybe"]), g["person"]["name"].lower()))
    return {"total": len(rows) - (0 if show_small else len(small)), "groups": ordered, "unknown": unknown,
            "small": small, "people": _who(session, list(photo_of))}


_last_small_count: tuple = (None, 0)  # (what the count was worked out from, the count)


def _count_small_unknown(session: Session, face_ids: list[int]) -> int:
    """How many of these unnamed faces, all failing face_job.comparable, look like nobody:
    those faces_to_answer leaves out. Comparing them with everyone takes 0.1 s for an
    event and seconds for a whole library, and status() is polled, so the last count is
    kept until a face, a name or a "not them" it was worked out from changes."""
    global _last_small_count
    if not face_ids:
        return 0
    faces = []
    for start in range(0, len(face_ids), 900):  # SQLite limits how many values one IN list may hold
        faces += session.execute(select(Face).where(Face.id.in_(face_ids[start:start + 900]))).scalars()
    ignored = set(session.execute(select(Person.id).where(Person.ignored.is_(True))).scalars())
    named = session.execute(select(Face.id, Face.sha256, Face.person_id).where(
        Face.person_source == "user", Face.descriptor.is_not(None))).all()
    basis = ([(f.id, f.sha256, f.rejected) for f in faces], ignored, named)
    kept, count = _last_small_count
    if kept != basis:
        count = sum(_bucket(f, close, ignored) == "unknown" for f, close in zip(faces, _rank(session, faces)))
        _last_small_count = (basis, count)
    return count


def _bucket(face: Face, close: list[tuple[int, float]], ignored: set[int]) -> str:
    """How a face is offered, by the rules the suggestions' reliability was measured
    with (each confirmed face matched against the others):

    "suggested", ticked to confirm: already suggested, or at least MATCH_THRESHOLD and
    clearly closer than the next person -- 98-100% right, small faces too;
    "maybe", to tick if it's them: that similar but a close call between two people, or
    from MAYBE_FROM and clearly closer (about 95%, and fewer once strangers are around);
    "unknown": the rest (about 30-60%), or looking most like an ignored stranger."""
    if face.person_source == "auto":
        return "suggested"
    if not close or close[0][0] in ignored:
        return "unknown"
    best, second = close[0][1], close[1][1] if len(close) > 1 else -1.0
    clear = best - second >= face_grouping.MATCH_MARGIN
    if best >= face_grouping.MATCH_THRESHOLD:
        return "suggested" if clear else "maybe"
    return "maybe" if best >= MAYBE_FROM and clear else "unknown"


def _sure(score: float) -> str:
    return "likely" if score >= LIKELY_FROM else "maybe" if score >= MAYBE_FROM else "guess"


def _rank(session: Session, faces: list[Face]) -> list[list[tuple[int, float]]]:
    """Up to five closest people per face (ignored strangers among them, filtered later)."""
    comparable = [f for f in faces if f.descriptor is not None]
    if not comparable:
        return [[] for _ in faces]
    named = session.execute(
        select(Face.descriptor, Face.person_id).where(Face.person_source == "user", Face.descriptor.is_not(None))
    ).all()
    if not named:
        return [[] for _ in faces]
    ranked = face_grouping.ranked_people(
        np.stack([fd.descriptor_from(f.descriptor) for f in comparable]),
        np.stack([fd.descriptor_from(d) for d, _ in named]), np.array([p for _, p in named], int),
        [set(json.loads(f.rejected or "[]")) for f in comparable], top=5,
    )
    by_id = {f.id: r for f, r in zip(comparable, ranked)}
    return [by_id.get(f.id, []) for f in faces]


def _people_photos(session: Session, faces: list[Face]) -> dict[str, list[str]]:
    """{sha256: names already confirmed in that photo}: who else is in the picture."""
    shas = {f.sha256 for f in faces}
    result = defaultdict(list)
    for sha, name in session.execute(
        select(Face.sha256, Person.name).join(Person, Person.id == Face.person_id)
        .where(Face.sha256.in_(shas), Face.person_source == "user", Person.ignored.is_not(True))
    ):
        result[sha].append(name)
    return result


def _who(session: Session, shas: list[str]) -> list[dict]:
    """The people in the event (confirmed or suggested), most photos first."""
    rows = session.execute(
        select(Person.id, Person.name, Person.favorite, func.count(func.distinct(Face.sha256)))
        .join(Face, Face.person_id == Person.id)
        .where(Face.sha256.in_(shas), Face.person_source.in_(("user", "auto")), Person.ignored.is_not(True))
        .group_by(Person.id)
    ).all()
    return [{"id": i, "name": n, "favorite": bool(f), "photos": c}
            for i, n, f, c in sorted(rows, key=lambda r: (-r[3], r[1].lower()))]


# --- 5: moments ---------------------------------------------------------------------------------

def moments(session: Session, scope, folder: str, bad_blur, gap: int = DEFAULT_GAP, hide_marked: bool = False) -> dict:
    """The event's photos in time order, cut into moments. Each photo carries its hints
    (bad blur, exposure, duplicate, turned) and who is in it; each moment its best
    photo by the quality score among those without such hints. With hide_marked, photos
    already marked for deletion are left out, after cutting: a moment stays the same
    moment, and one with nothing left goes."""
    photos = session.execute(
        select(Photo).where(_event_photos(scope, folder)).options(
            selectinload(Photo.quality_analysis), selectinload(Photo.reasons))
    ).scalars().all()
    bad = set(session.execute(select(Photo.id).where(_event_photos(scope, folder), bad_blur)).scalars())
    names = defaultdict(list)
    for sha, name, source in session.execute(
        select(Face.sha256, Person.name, Face.person_source).join(Person, Person.id == Face.person_id)
        .where(Face.sha256.in_([p.sha256 for p in photos if p.sha256]), Person.ignored.is_not(True),
               Face.person_source.in_(("user", "auto")))
    ):
        if name not in names[sha]:
            names[sha].append(name)
    photos.sort(key=lambda p: (_when(p) is None, _when(p) or 0, p.filename))
    result, current, last = [], [], None
    for photo in photos:
        when = _when(photo)
        if current and (when is None or last is None or (when - last).total_seconds() > gap):
            result.append(current)
            current = []
        current.append(photo)
        last = when
    if current:
        result.append(current)
    marked_hidden = 0
    if hide_marked:
        marked_hidden = sum(p.review_mark == "DELETE" for p in photos)
        result = [left for left in ([p for p in group if p.review_mark != "DELETE"] for group in result) if left]

    def item(p: Photo) -> dict:
        reasons = {r.reason for r in p.reasons}
        hints = []
        if p.id in bad:
            hints.append("bad_blur")
        if reasons & EXPOSURE_REASONS:
            hints.append("exposure")
        if p.duplicate_status == "EXACT_DUPLICATE":
            hints.append("duplicate")
        if p.suggested_rotation is not None:
            hints.append("rotation")
        return {
            "id": p.id, "filename": p.filename, "taken": _when(p).isoformat() if _when(p) else None,
            "dated": p.capture_date is not None,
            "thumbnail_url": f"/api/photos/{p.id}/thumbnail", "preview_url": f"/api/photos/{p.id}/preview",
            "score": p.quality_analysis.overall_quality_score if p.quality_analysis else None,
            "reasons": sorted(reasons), "hints": hints, "people": names.get(p.sha256, []),
            "review_mark": p.review_mark, "rating": p.rating, "blur_verdict": p.blur_verdict,
            "width": p.width, "height": p.height,
        }

    out = []
    for number, group in enumerate(result, start=1):
        items = [item(p) for p in group]
        clean = [i for i in items if not i["hints"]] or items
        best = max(clean, key=lambda i: i["score"] if i["score"] is not None else -1)
        out.append({
            "number": number, "start": items[0]["taken"], "end": items[-1]["taken"],
            "people": sorted({n for i in items for n in i["people"]}), "best": best["id"], "photos": items,
        })
    return {"gap": gap, "moments": out, "photos": len(photos), "marked_hidden": marked_hidden}


# --- answering faces ----------------------------------------------------------------------------

_FIELDS = ("person_id", "person_source", "match_score", "rejected", "group_key")


def answer_face(session: Session, face_id: int, action: str, person_id: int | None = None,
                name: str | None = None, stranger_id: int | None = None, sync: bool = True) -> dict:
    """"person" (it's person_id), "not" (it isn't person_id), "name" (a new or existing
    name), "not_face", or "ignore" (a stranger: never asked about again; stranger_id: the
    same stranger as an earlier face). No regrouping, so it's instant; the next face
    search groups and matches with the new answers. Returns how to take it back."""
    face = session.get(Face, face_id)
    if face is None:
        raise LookupError("No such face")
    before = {field: getattr(face, field) for field in _FIELDS}
    created = None
    if action == "name":
        person = face_labels.person_named(session, name or "", create=False)
        if person is None:
            person = face_labels.person_named(session, name or "")
            created = person.id
        person_id, action = person.id, "person"
    if action == "person":
        if person_id is None or session.get(Person, person_id) is None:
            raise LookupError("No such person")
        rejected = set(json.loads(face.rejected or "[]")) - {person_id}
        face.person_id, face.person_source, face.match_score, face.group_key = person_id, "user", None, None
        face.rejected = json.dumps(sorted(rejected)) if rejected else None
    elif action == "not":
        if person_id is None:
            raise ValueError("Say who it isn't")
        face.rejected = json.dumps(sorted(set(json.loads(face.rejected or "[]")) | {person_id}))
        if face.person_id == person_id:
            face.person_id, face.person_source, face.match_score = None, None, None
    elif action == "not_face":
        face.person_id, face.person_source, face.match_score, face.group_key = None, "not_face", None, None
    elif action == "ignore":
        if stranger_id is None:
            stranger = Person(name=f"(ignored) {uuid.uuid4().hex[:12]}", ignored=True)
            session.add(stranger)
            session.flush()
            stranger_id = created = stranger.id
        face.person_id, face.person_source, face.match_score, face.group_key = stranger_id, "user", None, None
    else:
        raise ValueError(f"Unknown action {action!r}")
    session.flush()
    if sync:
        face_job.sync_face_counts(session, [face.sha256])
    return {"face_id": face.id, "sha256": face.sha256, "before": before, "created": created,
            "person": {"id": face.person_id, "name": session.get(Person, face.person_id).name} if face.person_id else None}


def answer_faces(session: Session, answers: list[dict]) -> list[dict]:
    """Several answers in one go; returns the tokens to take them all back. Faces
    ignored with the same "together" value are one stranger (their look-alikes are
    matched to them from then on); without one, each is a stranger of its own."""
    tokens = []
    strangers: dict = {}
    for a in answers:
        key = a.get("together") if a["action"] == "ignore" else None
        token = answer_face(session, a["face_id"], a["action"], a.get("person_id"), a.get("name"),
                            strangers.get(key) if key is not None else None, sync=False)
        if key is not None:
            strangers[key] = token["person"]["id"]
        tokens.append(token)
    _sync_counts(session, [t["sha256"] for t in tokens])
    return tokens


def undo_faces(session: Session, tokens: list[dict]) -> None:
    """Takes answers back, last one first (a stranger goes with its first face)."""
    for token in reversed(tokens):
        undo_face(session, token, sync=False)
    _sync_counts(session, [t["sha256"] for t in tokens if t.get("sha256")])


def _sync_counts(session: Session, shas: list[str]) -> None:
    for start in range(0, len(shas), 500):
        face_job.sync_face_counts(session, shas[start:start + 500])


def undo_face(session: Session, token: dict, sync: bool = True) -> None:
    face = session.get(Face, token["face_id"])
    if face is None:
        return
    for field in _FIELDS:
        setattr(face, field, token["before"].get(field))
    session.flush()
    created = token.get("created")
    if created and not session.execute(select(Face.id).where(Face.person_id == created).limit(1)).first():
        person = session.get(Person, created)
        if person is not None:
            session.delete(person)
    if sync:
        face_job.sync_face_counts(session, [face.sha256])


# --- folders ---------------------------------------------------------------------------------------

def folders(session: Session, scope) -> list[dict]:
    """The library's folders with their photos (also those in subfolders), newest first."""
    # Dated by capture dates; by file dates only where no photo has one (file dates of
    # copied photos are the day they were copied).
    rows = [(d, n, dec or 0, cf or ff, cl or fl) for d, n, dec, cf, cl, ff, fl in session.execute(
        select(Photo.directory, func.count(),
               func.sum(case((Photo.review_mark.in_(("KEEP", "DELETE")), 1), else_=0)),  # as status() counts them
               func.min(Photo.capture_date), func.max(Photo.capture_date),
               func.min(Photo.filesystem_modified_date), func.max(Photo.filesystem_modified_date))
        .where(photo_in_library(scope)).group_by(Photo.directory)
    )]
    totals: dict[str, list] = {}
    roots = [r.rstrip("/") for r in scope or []]
    for directory, count, decided, first, last in rows:
        path = directory.rstrip("/")
        while True:  # the folder and each folder above it, up to its library folder
            entry = totals.setdefault(path, [0, [], [], 0])
            entry[0] += count
            entry[3] += decided
            entry[1] += [first] if first else []
            entry[2] += [last] if last else []
            if path in roots or not any(path.startswith(r + "/") for r in roots):
                break
            path = path.rsplit("/", 1)[0]
    # Packages (a Lightroom or Photos library) and the folders inside them are not events:
    # their photos still count in the folders above, but they aren't listed themselves.
    # A library folder that is itself a package stays: someone chose it.
    packages = [p for p in totals if p not in roots and is_package(p)]
    result = [{"path": p, "photos": c, "first": min(f).isoformat() if f else None,
               "last": max(l).isoformat() if l else None, "decided": d} for p, (c, f, l, d) in totals.items()
              if not any(p == k or p.startswith(k + "/") for k in packages)]
    return sorted(result, key=lambda r: r["last"] or "", reverse=True)
