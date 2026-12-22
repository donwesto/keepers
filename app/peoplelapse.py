"""PeopleLapse (experimental): one person through the years, as a video.

From a person's confirmed faces in a time window it picks the ones looking straight into
the camera (or at a chosen angle), clearly enough, spreads them evenly over the window,
lines them up -- the eyes level, at the same place and the same distance in every frame,
so the same frame of the original photo surrounds the face -- and writes an MP4.

Angle and sharpness come from the detector's five landmarks (Face.measures). Faces found
before those were kept are looked at once more, when their person is first picked.
Reads photos only. A video is written to a temporary folder to be played; it is only
kept when the user downloads it, and the leftovers are removed with the next video
and when the app closes.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import re
import tempfile
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import face_models
from app.config import AppConfig
from app.db.crud import photo_in_library
from app.db.models import Face, Person, Photo
from app.safe_file_operations import remove_app_data_file
from app.db.session import session_scope
from app.scanner import face_job
from app.scanner import faces as fd
from app.scanner.image_io import open_image_reduced

logger = logging.getLogger("keepers.app")

# The frame: width, height of the video; the eyes' distance as a share of the shorter side
# ("how close"); the eyes' height in the frame.
FORMATS = {"square": (1080, 1080), "landscape": (1920, 1080), "portrait": (1080, 1920)}
FRAMINGS = {"close": 0.26, "medium": 0.18, "wide": 0.12}
EYE_LINE = 0.42
FPS = 30

# Looking into the camera, as far as the head shows it: where the eyes themselves look
# can't be told from the landmarks, so a sideways glance can pass. yaw: -1 .. 1, how far the nose sits towards one eye; pitch: the
# nose's height between the eye line and the mouth; roll: degrees the head is tilted.
FRONTAL_PITCH = 0.57  # the middle of one person's faces
STRICTNESS = {  # how far from the wanted angle a face may be
    "strict": {"yaw": 0.12, "pitch": 0.09, "roll": 15.0},
    "normal": {"yaw": 0.20, "pitch": 0.14, "roll": 22.0},
    "loose": {"yaw": 0.32, "pitch": 0.20, "roll": 30.0},
}
MAX_LOOKING_AWAY = 0.45  # more than this isn't looking into the camera, whatever angle is wanted
MIN_SCORE = 0.85  # detector confidence
MIN_EYE_PX = 28  # eyes this far apart in the original at least, or the frame is mush
MIN_SHARP = 60.0  # Laplacian variance of the face at a fixed size
MIN_COVERED = 0.6  # this much of the frame must come from the photo (the rest is a blurred fill)
SPACINGS = {"any": None, "day": "%Y-%m-%d", "week": "%G-%V", "month": "%Y-%m"}


@dataclass
class Params:
    person_id: int
    start: int | None = None  # years, both included
    end: int | None = None
    seconds_per_photo: float = 0.5
    total_seconds: float = 30.0
    spacing: str = "day"  # at most one photo per ...
    newest_first: bool = False
    strictness: str = "strict"
    yaw: float = 0.0  # the wanted angle
    pitch: float = FRONTAL_PITCH
    format: str = "landscape"
    framing: str = "medium"
    exclude: list[int] = field(default_factory=list)  # the user's own picks: never ...
    include: list[int] = field(default_factory=list)  # ... and always, if in the window


@dataclass
class Pose:
    yaw: float
    pitch: float
    roll: float
    eye_distance: float  # in the units of the points given


def pose_of(points: list[tuple[float, float]]) -> Pose:
    """From the five landmarks in pixels: right eye, left eye, nose, mouth corners."""
    (rx, ry), (lx, ly), (nx, ny), (mrx, mry), (mlx, mly) = points
    dx, dy = lx - rx, ly - ry
    eye_distance = math.hypot(dx, dy)
    if eye_distance <= 0:
        return Pose(1.0, 0.0, 0.0, 0.0)
    cos, sin = dx / eye_distance, dy / eye_distance

    def level(x, y):  # with the eyes level, from the middle between them
        x, y = x - (rx + lx) / 2, y - (ry + ly) / 2
        return x * cos + y * sin, -x * sin + y * cos

    nose_x, nose_y = level(nx, ny)
    mouth_y = (level(mrx, mry)[1] + level(mlx, mly)[1]) / 2
    return Pose(yaw=nose_x / (eye_distance / 2), pitch=nose_y / mouth_y if mouth_y > 0 else 0.0,
                roll=math.degrees(math.atan2(dy, dx)), eye_distance=eye_distance)


def eye_positions(measures: dict, width: int, height: int) -> tuple[tuple[float, float], tuple[float, float]]:
    p = measures["points"]
    return (p[0] * width, p[1] * height), (p[2] * width, p[3] * height)


def frame_transform(right_eye, left_eye, size: tuple[int, int], framing: str) -> tuple[np.ndarray, float]:
    """(2x3 matrix from photo to frame, scale): the eyes level, their middle centred at
    EYE_LINE, their distance the framing's share of the frame's shorter side."""
    width, height = size
    dx, dy = left_eye[0] - right_eye[0], left_eye[1] - right_eye[1]
    distance = max(math.hypot(dx, dy), 1e-6)
    scale = FRAMINGS[framing] * min(width, height) / distance
    cos, sin = dx / distance * scale, dy / distance * scale
    mx, my = (right_eye[0] + left_eye[0]) / 2, (right_eye[1] + left_eye[1]) / 2
    return np.array([[cos, sin, width / 2 - (cos * mx + sin * my)],
                     [-sin, cos, height * EYE_LINE - (-sin * mx + cos * my)]], np.float64), scale


def covered_share(matrix: np.ndarray, photo_size: tuple[int, int], size: tuple[int, int]) -> float:
    """How much of the frame the photo fills."""
    width, height = size
    corners = np.array([[0, 0], [photo_size[0], 0], [photo_size[0], photo_size[1]], [0, photo_size[1]]], np.float32)
    mapped = cv2.transform(corners[None], matrix)[0].astype(np.float32)
    frame = np.array([[0, 0], [width, 0], [width, height], [0, height]], np.float32)
    area, _ = cv2.intersectConvexConvex(mapped, frame)
    return float(area) / (width * height)


def render_frame(image: Image.Image, measures: dict, size: tuple[int, int], framing: str) -> np.ndarray:
    """The face lined up (BGR). Where the frame runs past the photo: the photo blurred."""
    bgr = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    matrix, _ = frame_transform(*eye_positions(measures, bgr.shape[1], bgr.shape[0]), size, framing)
    frame = cv2.warpAffine(bgr, matrix, size, flags=cv2.INTER_AREA if matrix[0, 0] ** 2 + matrix[0, 1] ** 2 < 1 else cv2.INTER_CUBIC,
                           borderMode=cv2.BORDER_CONSTANT)
    inside = cv2.warpAffine(np.full(bgr.shape[:2], 255, np.uint8), matrix, size, flags=cv2.INTER_NEAREST)
    if inside.min() == 255:
        return frame
    filled = cv2.warpAffine(bgr, matrix, size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
    filled = (cv2.GaussianBlur(cv2.resize(filled, None, fx=0.1, fy=0.1), (0, 0), 6) * 0.6).astype(np.uint8)
    filled = cv2.resize(filled, size)
    mask = cv2.GaussianBlur(inside, (0, 0), 2)[..., None].astype(np.float32) / 255
    return (frame * mask + filled * (1 - mask)).astype(np.uint8)


def load_for_frame(path: str, photo_size: tuple[int, int], measures: dict, size: tuple[int, int], framing: str) -> Image.Image:
    """The photo, decoded no larger than the frame needs."""
    _, scale = frame_transform(*eye_positions(measures, *photo_size), size, framing)
    return open_image_reduced(path, max(1024, int(max(photo_size) * min(1.0, scale * 1.2))))


# --- which photos ---------------------------------------------------------------------------

def _candidates(session: Session, scope, params: Params) -> tuple[list[dict], dict, list[int], tuple[int, int] | None]:
    """(usable faces, why the others aren't, faces without measures yet, years there are)."""
    wanted = STRICTNESS[params.strictness]
    rows = session.execute(
        select(Face.id, Face.sha256, Face.measures, Face.score, Face.turned, Photo.id, Photo.capture_date, Photo.width,
               Photo.height, Photo.filename)
        .join(Photo, Photo.sha256 == Face.sha256)
        .where(Face.person_id == params.person_id, Face.person_source == "user", photo_in_library(scope))
        .order_by(Photo.id)
    ).all()
    seen, usable, missing = set(), [], []
    reasons: dict[str, int] = defaultdict(int)
    years = [r[6].year for r in rows if r[6] is not None]
    for face_id, _sha, measures, score, turned, photo_id, taken, width, height, filename in rows:
        if face_id in seen:  # exact copies of a picture share its faces
            continue
        seen.add(face_id)
        if taken is None:
            reasons["no capture date"] += 1
            continue
        if (params.start and taken.year < params.start) or (params.end and taken.year > params.end):
            continue
        if measures is None:
            missing.append(face_id)
            continue
        forced = face_id in params.include
        if not measures or turned:
            reasons["sideways, or not found again"] += 1
            continue
        m = json.loads(measures)
        if not width or not height:
            reasons["unknown photo size"] += 1
            continue
        pts = [(m["points"][i] * m["w"], m["points"][i + 1] * m["h"]) for i in range(0, 10, 2)]
        pose = pose_of(pts)
        eye_px = pose.eye_distance * max(width, height) / max(m["w"], m["h"])
        size = FORMATS[params.format]
        matrix, _ = frame_transform(*eye_positions(m, width, height), size, params.framing)
        covered = covered_share(matrix, (width, height), size)
        reason = None
        if abs(pose.yaw) > MAX_LOOKING_AWAY or abs(pose.yaw - params.yaw) > wanted["yaw"] \
                or abs(pose.pitch - params.pitch) > wanted["pitch"] or abs(pose.roll) > wanted["roll"]:
            reason = "not at this angle"
        elif score < MIN_SCORE or m["sharp"] < MIN_SHARP:
            reason = "not clear enough"
        elif eye_px < MIN_EYE_PX:
            reason = "too small"
        elif covered < MIN_COVERED:
            reason = "too close to the photo's edge"
        if reason and not forced:
            reasons[reason] += 1
            continue
        off = abs(pose.yaw - params.yaw) / wanted["yaw"] + abs(pose.pitch - params.pitch) / wanted["pitch"]
        usable.append({
            "id": face_id, "photo_id": photo_id, "crop_url": f"/api/faces/{face_id}/crop", "filename": filename,
            "taken": taken.isoformat(), "yaw": round(pose.yaw, 3), "pitch": round(pose.pitch, 3),
            "roll": round(pose.roll, 1), "eye_px": round(eye_px), "sharp": m["sharp"], "covered": round(covered, 2),
            "quality": round(math.log(max(eye_px, 1)) + 0.3 * math.log(max(m["sharp"], 1)) - 0.5 * off + covered, 3),
        })
    usable.sort(key=lambda c: c["taken"])
    return usable, dict(reasons), missing, (min(years), max(years)) if years else None


def _one_per_period(items: list[dict], spacing: str, keep: set[int]) -> list[dict]:
    fmt = SPACINGS[spacing]
    if fmt is None:
        return items
    best: dict[str, dict] = {}
    kept = []
    for item in items:
        if item["id"] in keep:
            kept.append(item)
            continue
        period = datetime.datetime.fromisoformat(item["taken"]).strftime(fmt)
        if period not in best or item["quality"] > best[period]["quality"]:
            best[period] = item
    return sorted(kept + list(best.values()), key=lambda c: c["taken"])


def spread_evenly(items: list[dict], count: int, keep: set[int] = frozenset()) -> list[dict]:
    """`count` of the time-sorted items, the best one per equal stretch of the time they
    span, so the years pass at a steady pace; stretches without a photo are made up with
    the best of the rest. `keep` are in whatever else happens."""
    forced = [i for i in items if i["id"] in keep]
    rest = [i for i in items if i["id"] not in keep]
    room = max(0, count - len(forced))
    if len(rest) <= room:
        return sorted(forced + rest, key=lambda c: c["taken"])
    if room == 0:
        return sorted(forced, key=lambda c: c["taken"])
    times = [datetime.datetime.fromisoformat(i["taken"]).timestamp() for i in rest]
    first, span = times[0], max(times[-1] - times[0], 1.0)
    bins: dict[int, dict] = {}
    for item, when in zip(rest, times):
        slot = min(room - 1, int((when - first) / span * room))
        if slot not in bins or item["quality"] > bins[slot]["quality"]:
            bins[slot] = item
    chosen = list(bins.values())
    taken = {i["id"] for i in chosen}
    chosen += sorted((i for i in rest if i["id"] not in taken), key=lambda c: -c["quality"])[:room - len(chosen)]
    return sorted(forced + chosen, key=lambda c: c["taken"])


def plan(session: Session, scope, params: Params) -> dict:
    """What a video with these settings would show, and everything it could."""
    items, reasons, missing, years = _candidates(session, scope, params)
    excluded = set(params.exclude)
    pool = [i for i in items if i["id"] not in excluded]
    forced = set(params.include)
    wanted = max(1, round(params.total_seconds / max(params.seconds_per_photo, 0.01)))
    chosen = spread_evenly(_one_per_period(pool, params.spacing, forced), wanted, forced)
    chosen_ids = [i["id"] for i in chosen]
    if params.newest_first:
        chosen_ids.reverse()
    return {
        "candidates": items, "selected": chosen_ids, "wanted": wanted,
        "seconds": round(len(chosen_ids) * params.seconds_per_photo, 1),
        "available": len(_one_per_period(pool, params.spacing, forced)),
        "left_out": reasons, "missing": len(missing), "years": years,
    }


# --- looking at faces once more ---------------------------------------------------------------

@dataclass
class _Job:
    state: str = "IDLE"
    phase: str = ""
    processed: int = 0
    total: int = 0
    result: dict = field(default_factory=dict)
    message: str = ""


class Controller:
    """One job at a time: reading a person's faces, or rendering a video."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.job = _Job()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        j = self.job
        return {"state": j.state, "phase": j.phase, "processed": j.processed, "total": j.total, "message": j.message, **j.result}

    def start(self, target, *args) -> None:
        with self._lock:
            if self.is_running():
                raise RuntimeError("People Lapse is busy")
            self.job = _Job(state="RUNNING")
            self._thread = threading.Thread(target=self._run, args=(target, args), daemon=True)
            self._thread.start()

    def _run(self, target, args) -> None:
        try:
            self.job.result = target(*args, self.job) or {}
            self.job.state = "DONE"
        except Exception as exc:  # noqa: BLE001 - reported in the page, never crashes the app
            logger.exception("PeopleLapse failed")
            self.job.state, self.job.message = "ERROR", str(exc)


controller = Controller()


def read_measures(config: AppConfig, scope, params: Params, job: _Job) -> dict:
    """Looks at the person's faces that don't have their measures yet, in the window."""
    with session_scope() as session:
        _, _, missing, _ = _candidates(session, scope, params)
        rows = session.execute(
            select(Face.id, Face.sha256, Face.x, Face.y, Face.w, Face.h, Face.turned).where(Face.id.in_(missing))).all()
        paths = dict(session.execute(select(Photo.sha256, Photo.path).where(Photo.sha256.in_({r[1] for r in rows}), photo_in_library(scope))).all())
    by_sha = defaultdict(dict)
    sideways = []
    for face_id, sha, x, y, w, h, turned in rows:
        if turned:
            sideways.append(face_id)
        else:
            by_sha[sha][face_id] = (x, y, w, h)
    detector = str(face_models.path_of(config, face_models.DETECTOR))
    recognizer = str(face_models.path_of(config, face_models.RECOGNIZER))

    def one(sha: str) -> dict[int, str] | None:
        try:
            image, _ = face_job._load(config, sha, paths[sha])
            return fd.measures_again(image, by_sha[sha], detector, recognizer)
        except Exception as exc:  # noqa: BLE001 - unreadable now: asked again next time
            logger.info("PeopleLapse couldn't read %s: %s", paths.get(sha), exc)
            return None

    job.phase, job.total = "Looking at the faces", len(by_sha)
    results = {face_id: "" for face_id in sideways}
    with ThreadPoolExecutor(face_job.THREADS) as pool:
        for found in pool.map(one, list(by_sha)):
            job.processed += 1
            if found:
                results.update(found)
            if len(results) >= 200:
                _save(results)
                results = {}
    _save(results)
    return {"looked_at": job.processed}


def _save(results: dict[int, str]) -> None:
    if results:
        with session_scope() as session:
            session.execute(update(Face), [{"id": i, "measures": m} for i, m in results.items()])


# --- the video -----------------------------------------------------------------------------------

def temp_dir() -> Path:
    return Path(tempfile.gettempdir()) / "keepers-peoplelapse"


def video_path(name: str) -> Path | None:
    """The temporary video of that name, or None (also for any name that isn't one)."""
    path = temp_dir() / name
    if "/" in name or not name.startswith("PeopleLapse_") or not name.endswith(".mp4") or not path.is_file():
        return None
    return path


def clear_temp() -> None:
    """Removes the temporary videos. Nothing the user downloaded is affected."""
    folder = temp_dir()
    if not folder.is_dir():
        return
    for old in folder.glob("PeopleLapse_*.mp4"):
        try:
            remove_app_data_file(old, folder)
        except (OSError, ValueError):
            pass


def video_name(person: str, params: Params) -> str:
    safe = re.sub(r"[^\w-]+", "_", person).strip("_") or "person"
    window = f"{params.start or 'all'}-{params.end or 'all'}"
    return f"PeopleLapse_{safe}_{window}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"


def _writer(path: Path, size: tuple[int, int]):
    for code in ("avc1", "mp4v"):  # H.264 plays in every browser; mp4v is the fallback
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*code), FPS, size)
        if writer.isOpened():
            return writer
    raise RuntimeError("Couldn't start writing a video")


def render_video(config: AppConfig, scope, params: Params, job: _Job) -> dict:
    with session_scope() as session:
        planned = plan(session, scope, params)
        by_id = {c["id"]: c for c in planned["candidates"]}
        order = planned["selected"]
        faces = {f.id: f for f in session.execute(select(Face).where(Face.id.in_(order))).scalars()}
        info = {i: (json.loads(f.measures), f.sha256) for i, f in faces.items()}
        photos = {p.id: (p.path, p.width, p.height) for p in session.execute(
            select(Photo).where(Photo.id.in_({by_id[i]["photo_id"] for i in order}))).scalars()}
        person = session.get(Person, params.person_id).name
    if not order:
        raise RuntimeError("No photos to make a video from")
    size = FORMATS[params.format]
    clear_temp()  # the previous one wasn't downloaded: it isn't needed any more
    temp_dir().mkdir(parents=True, exist_ok=True)
    name = video_name(person, params)
    writer = _writer(temp_dir() / name, size)
    repeats = max(1, round(params.seconds_per_photo * FPS))
    job.phase, job.total = "Making the video", len(order)
    shown = 0
    try:
        for face_id in order:
            measures, _sha = info[face_id]
            path, width, height = photos[by_id[face_id]["photo_id"]]
            try:
                image = load_for_frame(path, (width, height), measures, size, params.framing)
                frame = render_frame(image, measures, size, params.framing)
            except Exception as exc:  # noqa: BLE001 - one unreadable photo mustn't end the video
                logger.info("PeopleLapse left out %s: %s", path, exc)
                job.processed += 1
                continue
            for _ in range(repeats):
                writer.write(frame)
            shown += 1
            job.processed += 1
    finally:
        writer.release()
    return {"video": name, "url": f"/api/peoplelapse/videos/{name}", "photos": shown,
            "seconds": round(shown * repeats / FPS, 1)}


def frame_preview(session: Session, scope, face_id: int, format_: str, framing: str) -> bytes:
    """One frame as the video would show it, smaller (JPEG)."""
    face = session.get(Face, face_id)
    if face is None or not face.measures:
        raise LookupError("No such face")
    photo = session.execute(select(Photo).where(Photo.sha256 == face.sha256, photo_in_library(scope)).limit(1)).scalar_one_or_none()
    if photo is None:
        raise LookupError("No such photo")
    measures = json.loads(face.measures)
    width, height = FORMATS[format_]
    size = (width // 2, height // 2)
    image = load_for_frame(photo.path, (photo.width, photo.height), measures, size, framing)
    ok, data = cv2.imencode(".jpg", render_frame(image, measures, size, framing), [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise RuntimeError("Couldn't make the frame")
    return data.tobytes()
