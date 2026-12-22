"""Still from video: the settings, the error raised and the prepared clip (see __init__.py)."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

SAMPLE_FRAMES = 24        # frames read from the chosen part of the clip
WORK_LONG_SIDE = 640      # working size: alignment, mask and frame choice
COMPARE_LONG_SIDE = 320   # frames are compared with each other at this size
DEFAULT_SPAN_S = 12.0     # the part of a longer clip used unless another is chosen
DIFF = 30                 # 0-255: a pixel this far from another counts as different
AGREE = 10                # 0-255: closer than this, frames show the same (background test)
PATCH = 5                 # (compare size) differences are averaged over this square
TOLERANCE_PX = 1          # (compare size) a pixel may match a neighbour: parallax, blur
MIN_FRAMES = 3            # other frames needed at a pixel to judge it
COMMON = 0.5              # moving: agreed by less than this share of the best-agreed frame
MIN_REGION = 0.0006       # smaller moving specks (share of the frame) are ignored
FOREGROUND_HEIGHT = 0.18  # what moves counts as foreground from this share of the frame's height
FOREGROUND_AREA = 0.008   # ... or this share of its area; smaller things in the distance stay
FOREGROUND_NEAR = 0.03    # what moves this close to the foreground (share of the frame) goes with it
PEOPLE_GROW_PX = 3        # (working size) people outlines are grown by this much: hair, blur
AREA_COST = 0.25          # base suggestion: foreground fully in the picture counts this much
STUCK_COST = 4            # base suggestion: a person no other frame shows free counts this often
THING_MIN = 0.0008         # a clickable thing covers at least this share of the frame
WHOLE_LEFT = 0.05          # a clicked thing that no frame shows free beyond this share stays
GROW_PX = 4               # the automatic mark is grown by this much (working size)
CLOSE_PX = 4              # (compare size) gaps in what moves closed up to this much
EXTEND = 0.04             # a region may go this share of the frame further, where its donor differs
EDGE_PX = 8               # (working size) at the picture's edge a donor may be carried on this far
SEAM_PX = 10              # a patch may reach this much further, to where base and donor match
MIN_ALIGNMENT = 0.6       # correlation after lining up; below it a frame isn't used
MIN_MATCHES = 25          # matched feature points needed to line a frame up directly
MAX_DONORS = 3            # frames used for one region
WHOLE = 0.97              # a donor showing background over this share of a region gives all of it
REFINE_MAX = 0.01         # local lining up at full size may move a patch this share of the width
LIGHT_OUTLIER = 40        # (levels) ring pixels further apart than this show something else
LIGHT_MAX = 60            # (levels) the most a copied patch's light is changed
LOCAL_AREA = 1500         # (working-size pixels) patches this big get lined up on their own plane
LOCAL_CONTEXT = 0.3       # ... looking this far around them for the motion (share of their size)
LOCAL_POINTS = 4000       # ... fitted to at most this many points of the ring around them
LOCAL_MIN = 50            # ... of which this many must agree
LOCAL_MAX = 0.06          # ... the patch's corners move at most this share of the frame
LOCAL_GAIN = 0.02         # ... and kept only if the structure continues this much better
RING_PX = 12              # ring around a painted area that a donor frame must match
RING_TOLERANCE = 0.03     # share of that ring allowed to differ from the base
MIN_FREE_SHARE = 0.1      # share of a painted area some frame must show free before its rest counts as margin
KEEP_RUNS = 6             # result folders kept in the temporary folder

NO_SOURCE = 255           # label of a pixel no frame could fill


class StillError(Exception):
    """The clip can't be turned into a still (unreadable, too short, ...)."""


@dataclass
class Prepared:
    path: str
    stamp: tuple[int, float]            # size and mtime of the file when read
    width: int                          # full size, as shown
    height: int
    fps: float
    frame_count: int
    indices: list[int]                  # frame numbers read
    frames: list[np.ndarray]            # working-size BGR frames
    to_frame: list[np.ndarray]          # 3x3: reference coordinates -> this frame's
    alignment: list[float]              # correlation with the reference after lining up
    moving: list[float] = field(default_factory=list)  # share of the frame that moves
    base: int = 0                       # suggested base: least to replace that can be filled
    span: tuple[float, float] = (0.0, 0.0)
    prepare_ms: dict = field(default_factory=dict)
    people: list[np.ndarray] | None = None  # per frame, where it shows a person (own coordinates)

    @property
    def work_size(self) -> tuple[int, int]:
        h, w = self.frames[0].shape[:2]
        return w, h

    @property
    def scale(self) -> float:
        return self.width / self.work_size[0]

    def seconds(self, position: int) -> float:
        return self.indices[position] / self.fps if self.fps > 0 else 0.0
