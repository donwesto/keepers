"""Still from video, step 2: where each part of the still comes from (see __init__.py)."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from app.video_still.compare import (
    _agreement,
    _clean_mark,
    _compare_stack,
    _difference,
    _disk,
    _foreground,
    _lined_up,
    _people_lined_up,
    _ring_mismatch,
    _to_size,
    _to_work,
)
from app.video_still.params import (
    AGREE,
    CLOSE_PX,
    DIFF,
    EDGE_PX,
    EXTEND,
    GROW_PX,
    MAX_DONORS,
    MIN_FREE_SHARE,
    NO_SOURCE,
    PATCH,
    RING_PX,
    RING_TOLERANCE,
    SEAM_PX,
    THING_MIN,
    WHOLE,
    WHOLE_LEFT,
    Prepared,
)


@dataclass
class Plan:
    """Which frame each base pixel comes from, at working size."""
    base: int
    label: np.ndarray        # position of the source frame; base where unchanged; NO_SOURCE uncovered
    auto: np.ndarray         # the automatic mark
    painted: np.ndarray      # painted over (to remove) and not already marked
    donors: list[int]        # positions of the frames copied from, most pixels first
    things: np.ndarray       # what can be clicked: ids (0 = nothing), see _things
    thing_list: list[dict]


def _painted_free(stack, valid, base, painted, mask, others):
    """For painted pixels: per frame, where it shows something else than the base (the
    painted thing gone) and is to be trusted there. Also returns `painted` without the
    margin painted around the thing."""
    h, w = painted.shape
    free = np.zeros((len(stack), h, w), bool)
    base_frame = stack[base]
    ys, xs = np.nonzero(painted)
    differs = (np.abs(stack[:, ys, xs] - base_frame[ys, xs]).max(axis=-1) > DIFF) & valid[:, ys, xs]
    differs[base] = False
    # A frame where something else passes through the painted area differs there too.
    # It is told apart by the ring around the area: in a frame that shows the scene
    # behind it, the ring looks as in the base; a passer-by disturbs it.
    count, components = cv2.connectedComponents(painted.astype(np.uint8), connectivity=8)
    component_of = components[ys, xs]
    for c in range(1, count):
        region = components == c
        ring = cv2.dilate(region.astype(np.uint8), _disk(RING_PX)).astype(bool) & ~mask
        for i in others:
            inside = ring & valid[i]
            clean = (inside.sum() >= 0.5 * max(1, ring.sum())
                     and np.mean(_difference(stack[i][inside], base_frame[inside]) > DIFF) <= RING_TOLERANCE)
            if not clean:
                differs[i, component_of == c] = False
    # Painted pixels no frame disagrees with: either margin painted generously around the
    # thing (the base shows the scene there already), or a part of it that never leaves.
    # Margin touches the painted outline; what it encloses is the thing. Only when a real
    # part of the area is free in some frame is the rest margin; else the thing never
    # leaves, all of it stays, and noise isn't copied in as if it were free.
    free_somewhere = differs.any(axis=0)
    agreed = np.zeros((h, w), np.uint8)
    agreed[ys, xs] = ~free_somewhere
    free_map = np.zeros((h, w), np.uint8)
    free_map[ys, xs] = free_somewhere
    free_map = cv2.morphologyEx(free_map, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    margin = np.zeros((h, w), bool)
    for c in range(1, count):
        region = components == c
        if free_map[region].sum() < MIN_FREE_SHARE * region.sum():
            differs[:, component_of == c] = False
            continue
        outline = region & ~cv2.erode(region.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
        n, parts, stats, _ = cv2.connectedComponentsWithStats(agreed * region.astype(np.uint8), connectivity=4)
        touching = set(np.unique(parts[outline & (agreed > 0)]).tolist())
        speck = max(25, 0.01 * int(region.sum()))  # specks inside: the scene looks like the thing anyway
        kept = [k for k in range(1, n) if k in touching or stats[k, cv2.CC_STAT_AREA] < speck]
        margin |= np.isin(parts, kept) & region
    for i in others:
        free[i, ys, xs] = differs[i]
    return free, painted & ~margin


def _tolerant_apart(a: np.ndarray, a_low: np.ndarray, a_high: np.ndarray,
                    b: np.ndarray, b_low: np.ndarray, b_high: np.ndarray) -> np.ndarray:
    """How far two pictures are apart, per pixel, a neighbouring pixel allowed both ways."""
    outside_b = np.maximum(b_low - a, a - b_high).max(axis=-1)
    outside_a = np.maximum(a_low - b, b - a_high).max(axis=-1)
    return np.minimum(outside_a, outside_b)


def _spread(frame: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A frame slightly blurred, with its neighbourhood minimum and maximum."""
    blurred = cv2.GaussianBlur(frame, (5, 5), 0)
    kernel = np.ones((3, 3), np.uint8)
    return blurred, cv2.erode(blurred, kernel), cv2.dilate(blurred, kernel)


def _differs_from(spread: list, valid: np.ndarray, base: int, others: list[int]) -> np.ndarray:
    """Per frame, where it shows something else than the base."""
    n, h, w = valid.shape
    out = np.zeros((n, h, w), bool)
    for i in others:
        out[i] = (_tolerant_apart(*spread[base], *spread[i]) > DIFF) & valid[i]
    return out


def _grow_through(start: np.ndarray, allowed: np.ndarray, steps: int) -> np.ndarray:
    """What can be reached from `start` through `allowed` pixels in `steps` steps."""
    reached = start.copy()
    # Square and cross steps in turn grow round, not in boxes: a straight edge in the
    # middle of a pavement is what the eye finds first.
    kernels = (np.ones((3, 3), np.uint8), cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3)))
    for step in range(steps):
        grown = cv2.dilate(reached.astype(np.uint8), kernels[step % 2]).astype(bool) & (allowed | reached)
        if (grown == reached).all():
            break
        reached = grown
    return reached & ~start


def _fill_holes(mask: np.ndarray) -> np.ndarray:
    """The mask with every enclosed hole filled."""
    h, w = mask.shape
    outside = np.zeros((h + 2, w + 2), np.uint8)
    outside[1:-1, 1:-1] = mask
    flood = outside.copy()
    cv2.floodFill(flood, np.zeros((h + 4, w + 4), np.uint8), (0, 0), 2)
    return (flood[1:-1, 1:-1] != 2)


def plan(prepared: Prepared, base: int, add: np.ndarray | None = None, keep: np.ndarray | None = None,
         whole: bool = False) -> Plan:
    """Which frame each pixel of the still comes from. `add` and `keep`: masks at working
    size of what should go or stay besides what is found. With `whole` (things clicked on
    the page), each part of `add` goes entirely or not at all: if no frame shows what is
    behind it, it stays as the base shows it rather than leave a gap or a half."""
    w, h = prepared.work_size
    add = np.zeros((h, w), bool) if add is None else add
    keep = np.zeros((h, w), bool) if keep is None else keep
    stack, valid = _lined_up(prepared, base)
    valid[base] = True
    others = [i for i in range(len(stack)) if i != base and valid[i].any()]
    people = _people_lined_up(prepared, base)

    # What moves in the base, and where each other frame shows background. People don't
    # vote on what the background is: one who walks along with the camera would win.
    agreement = _agreement(*_compare_stack(stack, valid & ~people, base))
    # What moves in the base: shown by few frames where most agree on something else.
    # Only what is in front goes; people and cars further off stay as the base shows them.
    moving = _clean_mark(agreement.moving(base).astype(np.uint8), agreement.best.size)
    moving = cv2.morphologyEx(moving.astype(np.uint8), cv2.MORPH_CLOSE, _disk(CLOSE_PX)).astype(bool)
    small_people = _to_size(people[base], moving.shape[::-1])
    # What was clicked (or painted) to go and moves in the base: filled like what is in
    # front (other frames show what is behind it). What stays put is handled below.
    count, pieces = cv2.connectedComponents(add.astype(np.uint8), connectivity=8)
    moves_here = cv2.dilate(_to_work(moving, (w, h)).astype(np.uint8), _disk(GROW_PX)).astype(bool)
    chosen = np.unique(pieces[add & moves_here])
    chosen = np.isin(pieces, chosen[chosen > 0])
    moving = _foreground(moving | small_people)
    front = _to_work(moving, (w, h))
    # What can be clicked: what is in front, removed or kept (people and cars further
    # off can't be taken out cleanly from among other passers-by: no frame shows clearly
    # what is behind them, and their feet and the next passer-by come along).
    everything = front | _foreground(people[base])
    # A person in front goes as the model outlines them (finer than the comparison).
    _, outlined = cv2.connectedComponents(people[base].astype(np.uint8), connectivity=8)
    touched = np.unique(outlined[front & people[base]])
    auto = _fill_holes(front | np.isin(outlined, touched[touched > 0]) | chosen)
    auto = cv2.dilate(auto.astype(np.uint8), _disk(GROW_PX)).astype(bool) & ~keep
    # Clicked, and not part of what is in front: often small and further off, among
    # other passers-by, so filled only from frames that clearly show the background.
    picked = cv2.dilate(chosen.astype(np.uint8), _disk(GROW_PX)).astype(bool) & ~cv2.dilate(
        front.astype(np.uint8), _disk(2 * GROW_PX)).astype(bool)
    # Where each other frame shows the background (whole areas, not single pixels).
    clean = np.zeros((len(stack), h, w), bool)
    for i in others:
        c = agreement.clean(i).astype(np.uint8)
        c = cv2.morphologyEx(c, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        c = cv2.morphologyEx(c, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        clean[i] = _to_work(c, (w, h)) & valid[i] & ~people[i]
    # Looser: where each other frame doesn't clearly show something passing. An automatic
    # region is taken from one frame as far as it can, so its pieces fit together.
    usable = np.zeros((len(stack), h, w), bool)
    for i in others:
        m = cv2.dilate(agreement.moving(i).astype(np.uint8), np.ones((3, 3), np.uint8))
        usable[i] = valid[i] & ~_to_work(m, (w, h)) & ~people[i]

    painted = add & ~auto & ~keep
    if painted.any():
        free, painted = _painted_free(stack, valid, base, painted, auto | painted, others)
        for i in others:
            clean[i] = np.where(painted, free[i] & ~people[i], clean[i])
    mask = auto | painted

    label = np.full((h, w), base, np.uint8)
    blocked = np.zeros((h, w), bool)  # asked to go, but no frame shows what is behind it
    base_frame = stack[base]
    spread = [_spread(stack[i]) if (i == base or i in others) else None for i in range(len(stack))]
    differs = _differs_from(spread, valid, base, others)

    # Each region as a whole from the frame that shows background over (nearly) all of
    # it, the band around it matching best; only what that frame can't give from a second
    # or third. What none shows free: an automatic region keeps the base there (better a
    # passer-by than a patchwork), a painted one stays uncovered.
    count, regions = cv2.connectedComponents(mask.astype(np.uint8), connectivity=8)
    for r in range(1, count):
        region = regions == r
        # Around the region: what moves may go on there undetected, so a frame should
        # show background there too (not the same person a moment earlier).
        around = cv2.dilate(region.astype(np.uint8), _disk(3 * RING_PX)).astype(bool) & ~region
        open_ = region.copy()
        automatic = bool((region & auto).any())
        strict = automatic and bool((region & picked).sum() > 0.5 * region.sum())
        free = usable if automatic and not strict else clean
        ring = cv2.dilate(region.astype(np.uint8), _disk(RING_PX)).astype(bool) & ~mask
        for _ in range(MAX_DONORS):
            best, best_score = None, None
            for i in others:
                gain = int(np.count_nonzero(free[i] & open_))
                if gain == 0:
                    continue
                if automatic:
                    # Whole if any frame can, and then the one that fits in best: the
                    # picture just around the region matches the base most closely.
                    share = min(gain / open_.sum(), WHOLE)
                    score = (share, -_ring_mismatch(base_frame, stack[i], ring & valid[i]))
                else:
                    band = around & valid[i]
                    background = float(np.mean(clean[i][band])) if band.sum() >= 20 else 0.5
                    score = (gain * background ** 2, 0.0)
                if best_score is None or score > best_score:
                    best, best_score = i, score
            if best is None:
                break
            take = free[best] & open_
            if take.sum() < max(12, 0.03 * region.sum()):
                break
            if take.sum() >= WHOLE * open_.sum():
                take = open_ & valid[best]  # the few left are specks of the clean test
            label[take] = best
            open_ &= ~take
            if not open_.any():
                break
        given = label[region & ~open_]
        main = int(np.bincount(given).argmax()) if given.size else None
        if main is not None and strict:
            # Clicked: what is left comes from any frame that clearly shows it free, and
            # the area doesn't grow (more passers-by around it would come along).
            for i in others:
                if not open_.any():
                    break
                take = open_ & clean[i]
                label[take] = i
                open_ &= ~take
        elif main is not None and (region & auto).any():
            # Left over in an automatic region: what moves is certainly there in the
            # base, so it goes all the same, from the frame that gave most of it. And
            # the region goes on where the base differs from that frame while the frame
            # shows background: parts of what moves that look like something else that
            # passes (dark trousers, dark cars), or like what is behind (dark hair, a
            # dark café).
            # Right at the picture's edge the frame may miss a few pixels (it was shifted
            # to line up); its edge is carried on there, better than a strip of what moved.
            near = cv2.dilate(valid[main].astype(np.uint8), _disk(EDGE_PX)).astype(bool)
            label[open_ & auto & near & ~people[main]] = main
            open_ &= label == base
            for i in others:  # where that frame has someone itself: any frame without
                if not (open_ & auto).any():
                    break
                take = open_ & auto & usable[i]
                label[take] = i
                open_ &= ~take
            apart = cv2.blur(_difference(stack[base], stack[main]), (2 * PATCH + 1, 2 * PATCH + 1)) > AGREE
            more = _grow_through(region, (differs[main] | apart) & usable[main] & (label == base) & ~mask,
                                 int(EXTEND * max(w, h)))
            more = _fill_holes(region | more) & ~region & valid[main] & (label == base) & ~mask & ~keep
            label[more] = main
            auto = auto | more
            open_ &= ~auto
        # Painted: whatever is left goes too, wherever any frame shows it free.
        for i in others:
            if not (open_ & painted).any():
                break
            take = open_ & painted & free[i]
            label[take] = i
            open_ &= ~take
        label[open_ & painted] = NO_SOURCE
        if (strict or (whole and (region & painted).any())) and open_.sum() > WHOLE_LEFT * region.sum():
            label[region] = base  # better as recorded than a half or a gap
            blocked |= region

    # Each patch reaches out to where base and donor match: the edge of what moved
    # (motion blur, shadow) goes too, and the cut runs through matching picture.
    band = cv2.dilate(mask.astype(np.uint8), _disk(SEAM_PX)).astype(bool) & ~mask
    for i in [int(i) for i in np.unique(label) if i not in (base, NO_SOURCE)]:
        patch = label == i
        label[_grow_through(patch, band & clean[i] & differs[i] & (label == base), SEAM_PX)] = i

    sizes = {int(i): int(np.count_nonzero(label == i)) for i in np.unique(label) if i not in (base, NO_SOURCE)}
    donors = sorted(sizes, key=lambda i: -sizes[i])
    things, listed = _things(everything | auto | add | keep, label != base, people[base], blocked & add)
    return Plan(base=base, label=label, auto=auto, painted=painted, donors=donors, things=things, thing_list=listed)


def _things(candidates: np.ndarray, removed: np.ndarray, people: np.ndarray,
            blocked: np.ndarray) -> tuple[np.ndarray, list[dict]]:
    """What can be clicked in the base frame to remove or keep it: what is in front
    (moving, or outlined as a person), removed or not, each as one shape. A map of their ids
    (0: nothing; the largest first, at most 255) and for each whether it is removed in
    this result, whether it was asked to go but no frame shows what is behind it, and
    whether it looks like a person."""
    grown = cv2.dilate(candidates.astype(np.uint8), _disk(GROW_PX))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(grown, connectivity=8)
    h, w = candidates.shape
    order = [k for k in np.argsort(-stats[:, cv2.CC_STAT_AREA]) if k > 0
             and stats[k, cv2.CC_STAT_AREA] >= THING_MIN * h * w][:255]
    lookup = np.zeros(count, np.uint8)
    listed = []
    for n, k in enumerate(order, start=1):
        lookup[k] = n
        shape = labels == k
        area = int(stats[k, cv2.CC_STAT_AREA])
        listed.append({
            "id": n, "removed": bool(np.count_nonzero(shape & removed) > 0.3 * area),
            "blocked": bool((shape & blocked).any()),
            "person": bool(np.count_nonzero(shape & people) > 0.3 * area),
            "box": [int(v) for v in stats[k, :4]], "share": round(area / (h * w), 4),
        })
    return lookup[labels], listed
