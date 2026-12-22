"""Still from video: one frame of a clip, with what passes through it (people walking by,
cars) or what you paint over replaced by the background that other frames of the same
clip recorded there.

The idea of Frame Study: keep one base frame and copy a few whole patches into it from
other frames of the same recording, cut where the two frames match. There, base, patches
and frames were chosen by hand for two particular clips. Here they are worked out:

1. prepare(): read up to SAMPLE_FRAMES frames spread over the chosen part of the clip, at
   working size, and line each up with a reference frame (a perspective transform from
   matched feature points, so a camera that turns, shakes or walks forward is followed and
   people walking through don't pull it off). Frames that can't be lined up are left out.
2. What moves: frames are compared with each other pixel by pixel. What a frame shows at a
   pixel is background when about as many frames agree with it as with the best-agreed
   value there; a passer-by is seen in few frames at any one spot. (A median would not do:
   where a different car passes in most frames, the median is a mix of cars.)
3. compose(): mark in the base frame what moves in front of the camera: what is large in
   the picture (someone walking past close by, a car), with what moves right next to it.
   Smaller things further off (people in the distance) stay as they are. Painting adds to
   the mark or keeps something. Each marked region is filled as a whole from the one frame
   that shows background over it and fits in best around it (a second or third only where
   needed), the patch reaching out to where base and donor match. At full size each patch
   is lined up again on the picture right around it (when the camera moved, the near
   ground shifts otherwise than far walls) and its light matched to it. What no frame
   shows free stays as it is, or, if painted over, transparent ("uncovered"); the largest
   rectangle without such gaps is offered as a crop. The base frame suggested is the one
   whose foreground comes out most cleanly: what is cut off at a side of the picture (coming
   in or going out, so no frame nearby shows what is behind) counts most.

Someone who walks along with the camera stays at about the same spot in most frames and
would pass for background that way. When the model that outlines people is set up
(app/people_model.py), people found in a frame don't count towards the background, are
removed from the base and are never copied from another frame.

Nothing is written next to the video while you work: the results go to a temporary
folder. Saving copies one next to the video as a new file (app/api/routes_video_still.py).

The code is split by step: params.py (settings, StillError, Prepared), align.py (1),
compare.py and planning.py (2), render.py (3). This module keeps the state (the prepared
clip and its lock, the temporary folder) and prepare(), current() and compose(). The public names, and the
helpers other code uses, stay importable from app.video_still.
"""

from __future__ import annotations

import datetime
import logging
import tempfile
import threading
import time
import uuid
from pathlib import Path

import cv2
import numpy as np

from app.safe_file_operations import remove_app_data_file
from app.video import iter_frames, read_frames, video_info
from app.video_still.align import (
    default_span, _align_ecc, _at_edge, _correlation, _features, _gray, _homography, _stamp,
    _usable,
)
from app.video_still.compare import (
    Agreement, _agreement, _base_to, _clean_mark, _compare_stack, _disk, _foreground,
    _largest_rectangle, _lined_up, _people_lined_up, _to_size,
)
from app.video_still.params import (
    AGREE, AREA_COST, CLOSE_PX, COMMON, COMPARE_LONG_SIDE, DEFAULT_SPAN_S, DIFF, EDGE_PX, EXTEND,
    FOREGROUND_AREA, FOREGROUND_HEIGHT, FOREGROUND_NEAR, GROW_PX, KEEP_RUNS, LIGHT_MAX,
    LIGHT_OUTLIER, LOCAL_AREA, LOCAL_CONTEXT, LOCAL_GAIN, LOCAL_MAX, LOCAL_MIN, LOCAL_POINTS,
    MAX_DONORS, MIN_ALIGNMENT, MIN_FRAMES, MIN_FREE_SHARE, MIN_MATCHES, MIN_REGION, NO_SOURCE,
    PATCH, PEOPLE_GROW_PX, REFINE_MAX, RING_PX, RING_TOLERANCE, SAMPLE_FRAMES, SEAM_PX, STUCK_COST,
    THING_MIN, TOLERANCE_PX, WHOLE, WHOLE_LEFT, WORK_LONG_SIDE, Prepared, StillError,
)
from app.video_still.planning import Plan, plan
from app.video_still.render import (
    PALETTE, UNCOVERED_RGB, _copy_patches, _mask_overlay, _write_jpeg, _write_png,
)

# The public names, as before the split (many now live in the step modules).
__all__ = [
    "SAMPLE_FRAMES", "WORK_LONG_SIDE", "COMPARE_LONG_SIDE", "DEFAULT_SPAN_S", "DIFF", "AGREE",
    "PATCH", "TOLERANCE_PX", "MIN_FRAMES", "COMMON", "MIN_REGION", "FOREGROUND_HEIGHT",
    "FOREGROUND_AREA", "FOREGROUND_NEAR", "PEOPLE_GROW_PX", "AREA_COST", "STUCK_COST", "THING_MIN",
    "WHOLE_LEFT", "GROW_PX", "CLOSE_PX", "EXTEND", "EDGE_PX", "SEAM_PX", "MIN_ALIGNMENT",
    "MIN_MATCHES", "MAX_DONORS", "WHOLE", "REFINE_MAX", "LIGHT_OUTLIER", "LIGHT_MAX", "LOCAL_AREA",
    "LOCAL_CONTEXT", "LOCAL_POINTS", "LOCAL_MIN", "LOCAL_MAX", "LOCAL_GAIN", "RING_PX",
    "RING_TOLERANCE", "MIN_FREE_SHARE", "KEEP_RUNS", "NO_SOURCE", "StillError", "Prepared",
    "temp_dir", "busy", "default_span", "prepare", "current", "Agreement", "Plan", "plan",
    "PALETTE", "UNCOVERED_RGB", "clear_temp", "run_file", "RESULT_FILES", "compose",
]

logger = logging.getLogger("keepers.app")


_lock = threading.Lock()
_prepared: Prepared | None = None


def temp_dir() -> Path:
    return Path(tempfile.gettempdir()) / "keepers-video-still"


def busy() -> bool:
    return _lock.locked()


def prepare(path: str, span: tuple[float, float] | None = None, people=None) -> Prepared:
    """Read and line up the frames of the chosen part of the clip (seconds from, to).
    Kept for the next compose() calls until another clip or part is prepared.
    people: app/people_model.py's outline for a list of frames, when it is set up."""
    global _prepared
    with _lock:
        started = time.perf_counter()
        info = video_info(path)
        if info.frame_count < 3:
            raise StillError("This video is too short: it needs at least three frames.")
        start, end = span or default_span(info.duration)
        start = max(0.0, min(start, info.duration))
        end = max(start, min(end, info.duration))
        first = int(start * info.fps) if info.fps > 0 else 0
        last = min(info.frame_count - 1, max(first + 2, int(end * info.fps) if info.fps > 0 else info.frame_count - 1))
        count = min(SAMPLE_FRAMES, last - first + 1)
        indices = sorted(set(int(round(x)) for x in np.linspace(first, last, count)))
        frames_by_index = read_frames(path, indices, WORK_LONG_SIDE)
        indices = [i for i in indices if i in frames_by_index]
        if len(indices) < 3:
            raise StillError("Too few frames of this video could be read.")
        frames = [frames_by_index[i] for i in indices]
        sizes = {f.shape for f in frames}
        if len(sizes) != 1:
            raise StillError("The frames of this video don't all have the same size.")
        read_ms = (time.perf_counter() - started) * 1000
        t = time.perf_counter()
        outlines = None
        if people is not None:
            grow = _disk(PEOPLE_GROW_PX)
            outlines = [cv2.dilate(m.astype(np.uint8), grow).astype(bool) for m in people(frames)]
        people_ms = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        grays = [_gray(f) for f in frames]
        features = [_features(f) for f in frames]
        reference = len(frames) // 2
        to_frame: list[np.ndarray | None] = [None] * len(frames)
        to_frame[reference] = np.eye(3)
        # Outward from the reference: each frame directly against it, or, when too few
        # points match (the view has changed a lot), through its neighbour nearer to it.
        order = sorted(range(len(frames)), key=lambda i: abs(i - reference))[1:]
        for i in order:
            matrix, matches = _homography(features[reference], features[i])
            if matches < MIN_MATCHES:
                near = i - 1 if i > reference else i + 1
                step, step_matches = _homography(features[near], features[i])
                if step is not None and step_matches >= max(matches, 12) and to_frame[near] is not None:
                    matrix = step @ to_frame[near]
            to_frame[i] = matrix if matrix is not None else _align_ecc(grays[reference], grays[i])
        alignment = [1.0 if i == reference else _correlation(grays[reference], grays[i], to_frame[i])
                     for i in range(len(frames))]
        prepared = Prepared(path=path, stamp=_stamp(path), width=info.width, height=info.height, fps=info.fps,
                            frame_count=info.frame_count, indices=indices, frames=frames,
                            to_frame=[m for m in to_frame], alignment=alignment, span=(start, end),
                            people=outlines)
        align_ms = (time.perf_counter() - t) * 1000

        # Suggested base: the frame whose foreground can be removed most cleanly. What is
        # cut off at a side (coming in or going out: hard to tell whole, and the frames
        # around it don't show what's behind) counts fully; the rest only a little, as a
        # whole person in front comes out clean.
        # People count too, many times over where no other frame shows that spot free of
        # people: someone walking along with the camera can't be removed from there.
        # (Here frames are compared with people in: left out, a car beside them would be
        # too.)
        t = time.perf_counter()
        usable = _usable(prepared)
        stack, valid = _lined_up(prepared, reference)
        persons = _people_lined_up(prepared, reference)
        small, small_valid = _compare_stack(stack, valid, reference)
        agreement = _agreement(small, small_valid)
        small_people = np.stack([_to_size(m, small.shape[2:0:-1]) for m in persons])
        free = small_valid & ~small_people  # (valid there and no person)
        costs, prepared.moving = [], []
        area = agreement.best.size
        for i in range(len(frames)):
            if not usable[i]:
                costs.append(np.inf)
                prepared.moving.append(1.0)
                continue
            moving = _foreground(_clean_mark(agreement.moving(i).astype(np.uint8), area) | small_people[i])
            others_free = np.delete(free, i, axis=0).any(axis=0) if len(frames) > 1 else np.zeros_like(moving)
            stuck = moving & small_people[i] & ~others_free
            edge = float(_at_edge(moving).sum())
            if outlines is not None:
                # Lined up with the reference, a frame's own edges may fall outside it:
                # someone cut off there is looked for in the frame itself.
                own = _foreground(_to_size(outlines[i], small.shape[2:0:-1]))
                edge = max(edge, float(_at_edge(own).sum()))
            costs.append(float(AREA_COST * moving.sum() + edge + STUCK_COST * stuck.sum()))
            prepared.moving.append(float(moving.mean()))
        prepared.base = int(np.argmin(costs))
        prepared.prepare_ms = {"read": round(read_ms, 1), "align": round(align_ms, 1),
                               "suggest": round((time.perf_counter() - t) * 1000, 1)}
        if people is not None:
            prepared.prepare_ms["people"] = round(people_ms, 1)
        _prepared = prepared
        return prepared


def current(path: str, span: tuple[float, float] | None = None, people=None) -> Prepared:
    """The prepared clip for this file and part, preparing it if it isn't (or if people
    can be outlined now and weren't then)."""
    p = _prepared
    if (p is None or p.path != path or p.stamp != _stamp(path)
            or (people is not None and p.people is None)
            or (span is not None and tuple(round(x, 2) for x in span) != tuple(round(x, 2) for x in p.span))):
        return prepare(path, span, people)
    return p


def _new_run_dir() -> Path:
    root = temp_dir()
    root.mkdir(parents=True, exist_ok=True)
    runs = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime)
    for old in runs[:max(0, len(runs) - KEEP_RUNS + 1)]:
        _remove_run(old)
    folder = root / uuid.uuid4().hex
    folder.mkdir()
    return folder


def _remove_run(folder: Path) -> None:
    for file in folder.iterdir():
        try:
            remove_app_data_file(file, temp_dir())
        except (OSError, ValueError):
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


def clear_temp() -> None:
    """Removes the results that weren't saved. Nothing the user saved is affected."""
    root = temp_dir()
    if root.is_dir():
        for folder in root.iterdir():
            if folder.is_dir():
                _remove_run(folder)


def run_file(run: str, name: str) -> Path | None:
    """A file of a result (by its run id and name), or None for anything else."""
    if not (run.isalnum() and len(run) == 32) or name not in RESULT_FILES:
        return None
    path = temp_dir() / run / name
    return path if path.is_file() else None


RESULT_FILES = {"result.png", "crop.png", "base.jpg", "map.jpg", "mask.png", "things.png"}


def compose(path: str, base: int, add: np.ndarray | None = None, keep: np.ndarray | None = None,
            span: tuple[float, float] | None = None, whole: bool = False) -> dict:
    """Build the still with `base` (a position among the prepared frames) as base frame.
    Returns the report: what was used, the files written and how long each step took."""
    prepared = current(path, span)
    with _lock:
        if not 0 <= base < len(prepared.frames):
            raise StillError("That frame isn't one of the frames read.")
        w, h = prepared.work_size
        for name, painted in (("add", add), ("keep", keep)):
            if painted is not None and painted.shape != (h, w):
                raise StillError(f"The painted {name} mask has the wrong size.")
        started = time.perf_counter()
        plan_ = plan(prepared, base, add, keep, whole)
        plan_ms = (time.perf_counter() - started) * 1000

        # Full size: each needed frame is read once, in order; donors are lined up with
        # the base and copied in where the plan says.
        t = time.perf_counter()
        W, H = prepared.width, prepared.height
        scale = np.diag([prepared.scale, prepared.scale, 1.0])
        label_full = cv2.resize(plan_.label, (W, H), interpolation=cv2.INTER_NEAREST)
        base_full = None
        donor_frames: dict[int, np.ndarray] = {}
        donor_pixels: dict[int, int] = {}
        needed = {prepared.indices[base]: base, **{prepared.indices[d]: d for d in plan_.donors}}
        for index, frame in iter_frames(path, list(needed)):
            if frame.shape[:2] != (H, W):
                raise StillError("A frame came out in another size than the video's.")
            position = needed[index]
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            if position == base:
                base_full = rgb
            else:
                donor_frames[position] = rgb
        if base_full is None:
            raise StillError("The base frame couldn't be read again at full size.")
        replaced = np.zeros_like(base_full) if donor_frames else None
        if donor_frames:
            base_gray = cv2.cvtColor(base_full, cv2.COLOR_RGB2GRAY).astype(np.float32)
            marked = label_full != base
            for position, rgb in donor_frames.items():
                matrix = scale @ _base_to(prepared, base, position) @ np.linalg.inv(scale)
                where = label_full == position
                donor_pixels[position] = int(np.count_nonzero(where))
                _copy_patches(rgb, matrix, where, marked, base_full, base_gray, replaced, prepared.scale)
        read_ms = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        changed = (label_full != base) & (label_full != NO_SOURCE)
        uncovered = label_full == NO_SOURCE
        result = base_full.copy()
        if replaced is not None and changed.any():
            # A soft edge where copied pixels meet the base (the mark was grown, so the
            # blend stays clear of what was removed).
            feather = max(1.0, prepared.scale * 1.5)
            alpha = cv2.GaussianBlur(changed.astype(np.float32), (0, 0), feather)
            alpha = np.where(changed, np.maximum(alpha, 0.5), alpha)[..., None]
            source = np.where(changed[..., None], replaced, base_full).astype(np.float32)
            result = (base_full * (1 - alpha) + source * alpha).round().astype(np.uint8)
        missing = int(np.count_nonzero(uncovered))
        copy_ms = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        folder = _new_run_dir()
        if missing:
            rgba = np.dstack([result, np.where(uncovered, 0, 255).astype(np.uint8)])
            rgba[uncovered, :3] = 0
            result_bytes = _write_png(folder / "result.png", rgba)
            # Half the working size keeps the search quick; a cell counts as free only
            # when every pixel in it is.
            free = cv2.resize((plan_.label != NO_SOURCE).astype(np.float32), None, fx=0.5, fy=0.5,
                              interpolation=cv2.INTER_AREA) > 0.999
            x, y, cw, ch = _largest_rectangle(free)
            factor = W / free.shape[1]
            x0, y0 = int(np.ceil(x * factor)), int(np.ceil(y * factor))
            x1, y1 = min(W, int((x + cw) * factor)), min(H, int((y + ch) * factor))
            crop = {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}
            crop_bytes = _write_png(folder / "crop.png", result[y0:y1, x0:x1]) if x1 > x0 and y1 > y0 else 0
        else:
            result_bytes = _write_png(folder / "result.png", result)
            crop, crop_bytes = None, 0
        _write_jpeg(folder / "base.jpg", base_full)
        # Pixel map: the base dimmed, copied pixels in their donor's colour, gaps in magenta.
        overlay = result.astype(np.float32)
        overlay = overlay * 0.84 + np.array(PALETTE[0], np.float32) * 0.16
        colours = {}
        for k, donor in enumerate(plan_.donors):
            colour = np.array(PALETTE[1 + k % (len(PALETTE) - 1)], np.float32)
            colours[donor] = colour
            where = label_full == donor
            overlay[where] = result[where] * 0.28 + colour * 0.72
        overlay[uncovered] = UNCOVERED_RGB
        _write_jpeg(folder / "map.jpg", overlay.round().astype(np.uint8))
        _write_png(folder / "mask.png", _mask_overlay(plan_))
        if not cv2.imwrite(str(folder / "things.png"), plan_.things):  # ids as grey levels
            raise StillError("Couldn't write things.png")
        encode_ms = (time.perf_counter() - t) * 1000

    total = plan_ms + read_ms + copy_ms + encode_ms
    total_px = W * H
    sources = [{"position": base, "index": prepared.indices[base], "seconds": round(prepared.seconds(base), 3),
                "pixels": int(np.count_nonzero(label_full == base)), "role": "base",
                "colour": "rgb(%d,%d,%d)" % PALETTE[0]}]
    sources += [{"position": d, "index": prepared.indices[d], "seconds": round(prepared.seconds(d), 3),
                 "pixels": donor_pixels.get(d, 0), "role": "donor",
                 "colour": "rgb(%d,%d,%d)" % tuple(int(c) for c in colours[d])} for d in plan_.donors]
    return {
        "run": folder.name,
        "recordedAt": datetime.datetime.now().isoformat(timespec="seconds"),
        "input": Path(path).name,
        "width": W, "height": H,
        "base": base,
        "frames": sources,
        "replacedPixels": int(np.count_nonzero(changed)),
        "replacedShare": round(float(np.count_nonzero(changed)) / total_px, 4),
        "autoShare": round(float(plan_.auto.mean()), 4),
        "paintedShare": round(float(plan_.painted.mean()), 4),
        "uncoveredPixels": missing,
        "things": plan_.thing_list,
        "crop": crop,
        "resultPngBytes": result_bytes,
        "cropPngBytes": crop_bytes,
        "elapsedMs": {"plan": round(plan_ms, 1), "decode": round(read_ms, 1), "copy": round(copy_ms, 1),
                      "encode": round(encode_ms, 1), "total": round(total, 1)},
        "decoder": "OpenCV / FFmpeg",
    }
