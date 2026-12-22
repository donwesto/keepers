"""Background job: find the faces in the library's photos (face search).

Runs after every scan for the scanned folder's photos it hasn't looked at yet (new
photos, and a folder brought back into the library), and over the whole library when
the user asks for it. Steps:

1. Faces: for each picture not looked at yet (by content hash), find its faces on the
   original, decoded at reduced size -- and store box, descriptor and a small crop (app/scanner/faces.py). Resumable: each
   batch is stored as it finishes, and a picture that couldn't be read is tried again
   next time.
2. Counts: Photo.face_count from what was found (faces the user rejected left out).
3. People: unnamed faces that clearly look like someone the user named get that name as
   a suggestion ("auto"); the rest are grouped into look-alikes to be named
   (app/scanner/face_grouping.py). Only faces passing comparable() take part: tiny,
   uncertain or blurred (background) faces are left out of both.

Like all of app/scanner it only writes database fields and its own cache files; it
never touches a photo. It waits for a running rotation or blur check instead of
competing with it for the disk.
"""

from __future__ import annotations

import datetime
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app import face_models
from app import model_switches
from app.config import AppConfig
from app.db.crud import directory_within, photo_in_library, photo_is_present
from app.db.models import Face, FaceScan, Person, Photo, QualityAnalysis
from app.db.session import session_scope
from app.scanner import face_grouping
from app.scanner import faces as fd
from app.scanner.blur_job import blur_controller
from app.scanner.image_io import open_image_reduced
from app.scanner import rotation_job
from app.scanner.rotation_job import rotation_controller

logger = logging.getLogger("keepers.app")

THREADS = 3  # decoding and the networks release the GIL
WRITE_BATCH = 50
# Faces good enough to compare, in two steps: (1) smaller or less certain ones give
# unreliable descriptors; (2) blurred ones are mostly out-of-focus background faces.
# Both count as faces but are never grouped, offered for naming or named automatically
# (a face the user named stays named).
MIN_COMPARE_PX = 40
MIN_COMPARE_SCORE = 0.85
# Laplacian variance of the 128 px crop (faces.crop_sharpness). On a real library of
# ~48,000 faces this left out about 1 in 9 of the open faces passing step 1, while only
# ~4% of the faces the user had named are this blurry.
MIN_COMPARE_SHARPNESS = 30.0


class FaceController:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict = {"state": "IDLE"}

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        return dict(self._status)

    def start(self, config: AppConfig, scope_roots: list[str], everything: bool = False,
              folder: str | None = None) -> None:
        with self._lock:
            if self.is_running():
                raise RuntimeError("Face search is already running")
            model_switches.require(config, "faces")
            if not face_models.is_ready(config):
                raise RuntimeError("The face models aren't installed yet")
            self._status = {"state": "RUNNING", "phase": "Preparing", "processed": 0, "total": 0}
            self._thread = threading.Thread(target=self._run, args=(config, scope_roots, everything, folder), daemon=True)
            self._thread.start()

    def _progress(self, phase: str, processed: int, total: int) -> None:
        self._status.update(phase=phase, processed=processed, total=total)

    def _run(self, config: AppConfig, scope_roots: list[str], everything: bool, folder: str | None) -> None:
        try:
            summary = run_face_search(config, scope_roots, everything=everything, folder=folder, progress=self._progress)
            self._status = {"state": "DONE", **summary}
        except Exception as exc:  # noqa: BLE001 - reported in the UI, never crashes the app
            logger.exception("Face search failed")
            self._status = {"state": "ERROR", "message": str(exc)}


face_controller = FaceController()


# --- step 1: finding faces -------------------------------------------------------------

def waiting_for_search(column=Face.sha256):
    """SELECT of the pictures (or, by Face.id, the faces) with a face whose crop was
    deleted while it was ignored (app/ignored_faces.py) and that the user has stopped
    ignoring since: they count as not looked at. Faces still ignored are not searched for
    again."""
    return (
        select(column).outerjoin(Person, Person.id == Face.person_id)
        .where(Face.crop_removed.is_(True), Face.person_source.is_distinct_from("not_face"), Person.ignored.is_not(True))
    )


def _todo(config: AppConfig, scope_roots: list[str] | None, everything: bool,
          folder: str | None = None) -> list[tuple[str, str]]:
    """(sha256, path) of library pictures not looked at yet (or waiting_for_search): all of them (everything),
    those in `folder` (the folder a scan just went through, or an event being cleaned up;
    photos already marked for deletion are left out, which saves the slow part), or else
    those scanned since face search was set up."""
    stmt = (
        select(Photo.sha256, Photo.path)
        .where(Photo.scan_status == "ANALYZED", Photo.sha256.is_not(None), photo_in_library(scope_roots),
               or_(Photo.sha256.not_in(select(FaceScan.sha256)), Photo.sha256.in_(waiting_for_search())))
        .order_by(Photo.id)
    )
    if folder is not None and not everything:
        stmt = stmt.where(directory_within(folder), Photo.review_mark.is_distinct_from("DELETE"))
    elif not everything:
        since = face_models.enabled_at(config)
        if since is None:
            return []
        stmt = stmt.join(QualityAnalysis).where(
            QualityAnalysis.analysis_timestamp >= datetime.datetime.fromisoformat(since))
    with session_scope() as session:
        rows = session.execute(stmt).all()
    return list({sha: path for sha, path in rows}.items())  # one per picture (exact copies share it)


def _load(config: AppConfig, sha: str, path: str) -> tuple[Image.Image, str]:
    return open_image_reduced(path, fd.DETECT_MAX_EDGE), "original"


def _find_one(config: AppConfig, sha: str, path: str):
    """(sha, source, faces) or (sha, None, None) when the picture can't be read now."""
    try:
        image, source = _load(config, sha, path)
        return sha, source, fd.find_faces(
            image, str(face_models.path_of(config, face_models.DETECTOR)),
            str(face_models.path_of(config, face_models.RECOGNIZER)))
    except Exception as exc:  # noqa: BLE001 - unreadable now (drive gone, corrupt): try again next time
        logger.info("Couldn't look for faces in %s: %s", path, exc)
        return sha, None, None


def _store(session: Session, config: AppConfig, sha: str, source: str, found: list[fd.FoundFace]) -> None:
    for number, face in enumerate(found):
        fd.save_crop(config.face_crops_dir, sha, number, face.crop)
        x, y, w, h = face.box
        session.add(Face(
            sha256=sha, number=number, x=x, y=y, w=w, h=h, score=round(face.score, 4),
            size_px=face.size_px, turned=face.turned, descriptor=fd.descriptor_bytes(face.descriptor),
            measures=face.measures, sharpness=fd.crop_sharpness(face.crop),
        ))
    session.add(FaceScan(sha256=sha, faces=len(found), source=source))


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Shared part of two boxes (x, y, w, h): 0 = apart, 1 = the same."""
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    union = a[2] * a[3] + b[2] * b[3] - ix * iy
    return ix * iy / union if union > 0 else 0.0


def _restore(session: Session, config: AppConfig, sha: str, found: list[fd.FoundFace]) -> int:
    """Gives the faces of an already searched picture that wait for it their crop (and
    a fresh descriptor) back; its other faces, and all names, stay as they are."""
    restored = 0
    for face in session.execute(
            select(Face).where(Face.sha256 == sha, Face.id.in_(waiting_for_search(Face.id)))).scalars().all():
        box = (face.x, face.y, face.w, face.h)
        same = max(found, key=lambda f: _overlap(box, f.box), default=None)
        if same is None or _overlap(box, same.box) < 0.5:
            if face.person_source != "user":  # not a face by today's models; a name is kept
                session.delete(face)
            continue
        fd.save_crop(config.face_crops_dir, sha, face.number, same.crop)
        face.descriptor, face.measures = fd.descriptor_bytes(same.descriptor), same.measures
        face.sharpness = fd.crop_sharpness(same.crop)
        face.crop_removed = None
        restored += 1
    return restored


def find_missing_faces(config: AppConfig, todo: list[tuple[str, str]], progress) -> tuple[int, int]:
    """(pictures looked at, faces found)."""
    looked, found_total = 0, 0
    with ThreadPoolExecutor(THREADS) as pool:
        for start in range(0, len(todo), WRITE_BATCH):
            batch = todo[start:start + WRITE_BATCH]
            results = list(pool.map(lambda t: _find_one(config, *t), batch))
            with session_scope() as session:
                for sha, source, found in results:
                    if source is None:
                        continue
                    if session.get(FaceScan, sha) is not None:
                        found_total += _restore(session, config, sha, found)
                    else:
                        _store(session, config, sha, source, found)
                        found_total += len(found)
                    looked += 1
            progress("Finding faces", min(start + WRITE_BATCH, len(todo)), len(todo))
    return looked, found_total


# --- steps 2/3: counts, suggestions and groups ------------------------------------------

def sync_face_counts(session: Session, shas: list[str] | None = None) -> None:
    """Photo.face_count from the faces found (for pictures face search has looked at)."""
    counted = (
        select(func.count(Face.id))
        .where(Face.sha256 == Photo.sha256, Face.person_source.is_distinct_from("not_face"))
        .scalar_subquery()
    )
    stmt = update(Photo).where(Photo.sha256.in_(select(FaceScan.sha256))).values(face_count=counted)
    if shas is not None:
        stmt = stmt.where(Photo.sha256.in_(shas))
    session.execute(stmt.execution_options(synchronize_session=False))


def measure_missing_sharpness(session: Session, config: AppConfig) -> int:
    """Faces stored before their sharpness was kept get it from their stored crop (the
    app's own cache, never a photo). A face whose crop can't be read stays unmeasured."""
    rows = session.execute(select(Face.id, Face.sha256, Face.number).where(Face.sharpness.is_(None))).all()
    values = [{"id": face_id, "sharpness": sharp} for face_id, sha, number in rows
              if (sharp := fd.stored_crop_sharpness(config.face_crops_dir, sha, number)) is not None]
    if values:
        session.execute(update(Face), values)
    return len(values)


def comparable(face_size_px: int, score: float, sharpness: float | None = None) -> bool:
    """Step 1: big and certain enough; step 2: sharp enough (not measured yet = passes)."""
    return (face_size_px >= MIN_COMPARE_PX and score >= MIN_COMPARE_SCORE
            and (sharpness is None or sharpness >= MIN_COMPARE_SHARPNESS))


def regroup(session: Session, scope_roots: list[str] | None) -> dict:
    """Suggests names for unnamed faces that look like a named person, and groups the
    remaining unnamed faces of the library into look-alikes. No image is read, but a big
    library takes seconds: see RegroupController for doing it after answering."""
    changes, summary = _plan_regroup(session, scope_roots)
    _write_regroup(session, changes)
    return summary


def _write_regroup(session: Session, changes: dict[int, dict]) -> None:
    if changes:
        session.execute(update(Face), [{"id": face_id, **values} for face_id, values in changes.items()])


def _plan_regroup(session: Session, scope_roots: list[str] | None) -> tuple[dict[int, dict], dict]:
    """What regroup() has to change (face id -> new values), and its summary. Only reads."""
    present = select(Photo.sha256).where(photo_is_present())
    in_library = {sha for (sha,) in session.execute(select(Photo.sha256).where(photo_in_library(scope_roots)))}
    rows = session.execute(
        select(Face.id, Face.sha256, Face.descriptor, Face.person_id, Face.person_source, Face.rejected,
               Face.size_px, Face.score, Face.sharpness, Face.group_key, Face.match_score,
               Face.crop_removed)
        .where(Face.descriptor.is_not(None), Face.sha256.in_(present))
    ).all()
    named = [r for r in rows if r.person_source == "user" and r.person_id is not None]
    # A face without its picture that is no longer ignored can't be shown for naming: it
    # waits until the next face search has cut it out again.
    open_faces = [r for r in rows if r.person_source in (None, "auto") and comparable(r.size_px, r.score, r.sharpness)
                  and not (r.crop_removed and r.person_source is None)]

    matches = face_grouping.match_people(
        np.stack([fd.descriptor_from(r.descriptor) for r in open_faces]) if open_faces else np.empty((0, 128), np.float32),
        np.stack([fd.descriptor_from(r.descriptor) for r in named]) if named else np.empty((0, 128), np.float32),
        np.array([r.person_id for r in named], int),
        [set(json.loads(r.rejected or "[]")) for r in open_faces],
    )
    changes: dict[int, dict] = {}
    compared = {r.id for r in open_faces}
    for row in rows:  # a suggestion made before the sharpness check is taken back
        if row.person_source == "auto" and row.id not in compared:
            changes[row.id] = {"person_id": None, "person_source": None, "match_score": None}
    unnamed = []
    for row, (person, score) in zip(open_faces, matches):
        if person is not None:
            changes[row.id] = {"person_id": person, "person_source": "auto", "match_score": round(score, 4), "group_key": None}
        else:
            if row.person_source == "auto":
                changes[row.id] = {"person_id": None, "person_source": None, "match_score": None}
            if row.sha256 in in_library:
                unnamed.append(row)
    keys = face_grouping.group_faces(np.stack([fd.descriptor_from(r.descriptor) for r in unnamed])) if unnamed else []
    for row, key in zip(unnamed, keys):
        changes.setdefault(row.id, {})["group_key"] = int(key)
    grouped = {r.id for r in unnamed}
    for row in rows:  # everything else is in no group
        if row.id not in grouped and row.group_key is not None:
            changes.setdefault(row.id, {})["group_key"] = None
    # Only rows that really change are written: this runs after every naming click, and
    # rewriting every open face each time made those clicks slow.
    current = {row.id: row for row in rows}
    changes = {face_id: values for face_id, values in changes.items()
               if any(getattr(current[face_id], column) != value for column, value in values.items())}
    return changes, {
        "suggested": sum(1 for person, _ in matches if person is not None),
        "groups": int(max(keys) + 1) if len(keys) else 0,
    }


def _face_labels_now(session: Session) -> list:
    """Everything a regrouping depends on or changes that can change while it is worked out."""
    return session.execute(
        select(Face.id, Face.person_id, Face.person_source, Face.rejected, Face.group_key, Face.match_score,
               Face.crop_removed)
        .where(Face.descriptor.is_not(None)).order_by(Face.id)
    ).all()


class RegroupController:
    """Regroups in the background, after the answer that asked for it was saved, so
    correcting one face doesn't wait for the whole library to be matched again.

    One worker at a time; requests made meanwhile are covered by one more round. The
    result is worked out without holding SQLite's write lock (other answers can be saved)
    and written only if no face changed since: a result based on older answers could
    undo a newer one, so it is thrown away and worked out again."""

    TRIES = 3  # then the lock is held throughout, so constant changes (a face search) can't starve it

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._wanted: list[str] | None = None
        self._requests = 0

    def is_running(self) -> bool:
        thread = self._thread  # the worker clears it when it is done
        return thread is not None and thread.is_alive()

    def request(self, scope_roots: list[str] | None) -> None:
        """Call after committing the change."""
        with self._lock:
            self._wanted = scope_roots
            self._requests += 1
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()

    def _run(self) -> None:
        done = 0
        while True:
            with self._lock:
                if self._requests == done:
                    self._thread = None
                    return
                scope, asked = self._wanted, self._requests
            try:
                if not self._regroup(scope, asked):
                    continue  # newer answers came in: start over with those
            except Exception:  # noqa: BLE001 - the answers are saved; the next one or a face search regroups again
                logger.exception("Couldn't match the faces again")
            done = asked

    def _regroup(self, scope: list[str] | None, asked: int) -> bool:
        for attempt in range(self.TRIES + 1):
            with session_scope() as session:
                if attempt == self.TRIES:
                    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    regroup(session, scope)
                    return True
                before = _face_labels_now(session)
                changes, _summary = _plan_regroup(session, scope)
                session.rollback()
                if self._requests != asked:
                    return False
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                if _face_labels_now(session) == before:
                    _write_regroup(session, changes)
                    return True
            if self._requests != asked:
                return False
        return True


regroup_controller = RegroupController()


def run_face_search(config: AppConfig, scope_roots: list[str] | None, everything: bool = False,
                    folder: str | None = None, progress=lambda phase, done, total: None) -> dict:
    while rotation_controller.is_running() or blur_controller.is_running():
        progress("Waiting for the rotation and blur checks", 0, 0)
        time.sleep(2)
    todo = _todo(config, scope_roots, everything, folder)
    looked, found = find_missing_faces(config, todo, progress) if todo else (0, 0)
    progress("Grouping faces", 0, 1)
    with session_scope() as session:
        measure_missing_sharpness(session, config)
        sync_face_counts(session)
        people = regroup(session, scope_roots)
    if todo:  # faces are evidence for (and against) turning a photo
        progress("Updating rotation suggestions", 0, 1)
        try:
            rotation_job.update_suggestions(config, [sha for sha, _path in todo])
        except Exception:  # noqa: BLE001 - never fail the face search over it
            logger.exception("Couldn't update rotation suggestions after face search")
    return {
        "looked_at": looked,
        "unreadable": len(todo) - looked,
        "faces_found": found,
        **people,
        "everything": everything,
        "finished_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
