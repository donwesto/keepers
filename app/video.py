"""Reading MOV and MP4 files: their size and length, a frame for the thumbnail, any
frames by number, and when they were recorded.

Read-only: files are opened with OpenCV (its bundled FFmpeg) or plainly for reading,
never written. Frames come out in the orientation the video is shown in (OpenCV
applies the rotation an iPhone stores in the file).
"""

from __future__ import annotations

import datetime
import struct
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.config import VIDEO_EXTENSIONS

# Reading frame by frame is exact; jumping to a frame decodes from the keyframe before it
# (about a second of video on a phone), so it is faster across longer stretches. Up to
# this many frames between two wanted ones are read through.
_READ_THROUGH = 30


class VideoError(Exception):
    """The file can't be read as a video."""


@dataclass
class VideoInfo:
    width: int  # as shown, after rotation
    height: int
    fps: float
    frame_count: int

    @property
    def duration(self) -> float:
        return self.frame_count / self.fps if self.fps > 0 else 0.0


def is_video(path: str | Path) -> bool:
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


def _open(path: str | Path) -> cv2.VideoCapture:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        capture.release()
        raise VideoError(f"Can't read {Path(path).name} as a video")
    return capture


def video_info(path: str | Path) -> VideoInfo:
    capture = _open(path)
    try:
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        ok, frame = capture.read()
        if not ok or frame is None:
            raise VideoError(f"{Path(path).name} has no frame that can be read")
        height, width = frame.shape[:2]
    finally:
        capture.release()
    return VideoInfo(width=width, height=height, fps=fps, frame_count=max(count, 1))


def _scaled(frame: np.ndarray, long_side: int | None) -> np.ndarray:
    if not long_side:
        return frame
    h, w = frame.shape[:2]
    factor = long_side / max(h, w)
    if factor >= 1:
        return frame
    return cv2.resize(frame, (round(w * factor), round(h * factor)), interpolation=cv2.INTER_AREA)


def iter_frames(path: str | Path, indices: list[int], long_side: int | None = None):
    """(number, frame) for the frames with these numbers, in order (BGR, as shown), scaled
    down to `long_side` if given. One at a time, so full-size frames of a 4K clip don't
    all sit in memory. A frame that can't be decoded is left out."""
    wanted = sorted(set(i for i in indices if i >= 0))
    if not wanted:
        return
    capture = _open(path)
    try:
        position = 0  # the number of the frame the next read() returns
        for index in wanted:
            if index - position > _READ_THROUGH or index < position:
                capture.set(cv2.CAP_PROP_POS_FRAMES, index)
                position = index
            while position < index:
                if not capture.grab():  # decodes without converting: cheaper than read()
                    break
                position += 1
            ok, frame = capture.read()
            if not ok or frame is None:
                return  # past the last frame that decodes
            position += 1
            yield index, _scaled(frame, long_side)
    finally:
        capture.release()


def read_frames(path: str | Path, indices: list[int], long_side: int | None = None) -> dict[int, np.ndarray]:
    """The frames with these numbers, all at once (see iter_frames)."""
    return dict(iter_frames(path, indices, long_side))


def thumbnail_image(path: str | Path) -> Image.Image:
    """The frame shown for the video in the library: one second in (or the middle of a
    shorter clip), where the first frame is often still dark or blurred."""
    info = video_info(path)
    index = min(round(info.fps) if info.fps > 0 else 0, info.frame_count // 2)
    frames = read_frames(path, [index]) or read_frames(path, [0])
    if not frames:
        raise VideoError(f"{Path(path).name} has no frame that can be read")
    frame = next(iter(frames.values()))
    return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


# --- When it was recorded, from the boxes of the MP4/QuickTime file ------------------------
#
# The movie header (mvhd) holds a creation time that is set anew when a clip is saved
# again (trimmed, shared, exported). Apple devices also write the time of the recording
# itself under moov > meta, key "com.apple.quicktime.creationdate"; that one wins.

_MAC_EPOCH_OFFSET = 2082844800  # seconds from 1904-01-01 (QuickTime) to 1970-01-01
_APPLE_CREATION_DATE = b"com.apple.quicktime.creationdate"
_METADATA_LIMIT = 1 << 20  # no list of metadata keys is anywhere near this long


def _boxes(f, start: int, end: int):
    """(type, payload start, payload end) of each box between start and end."""
    position = start
    while position + 8 <= end:
        f.seek(position)
        header = f.read(8)
        if len(header) < 8:
            return
        size, kind = struct.unpack(">I4s", header)
        payload = position + 8
        if size == 1:  # 64-bit size follows
            size = struct.unpack(">Q", f.read(8))[0]
            payload += 8
        elif size == 0:  # to the end of the file
            size = end - position
        if size < 8:
            return
        yield kind, payload, min(position + size, end)
        position += size


def _child(f, start: int, end: int, *kinds: bytes) -> tuple[int, int] | None:
    """(payload start, payload end) of the box at this path of types, or None."""
    for wanted in kinds:
        for kind, payload, stop in _boxes(f, start, end):
            if kind == wanted:
                start, end = payload, stop
                break
        else:
            return None
    return start, end


def _apple_date_in(f, start: int, end: int) -> datetime.datetime | None:
    """The Apple creation date in the meta box with this payload."""
    f.seek(start)
    if f.read(4) == b"\0\0\0\0":  # MP4's meta starts with version and flags, QuickTime's doesn't
        start += 4
    keys, items = _child(f, start, end, b"keys"), _child(f, start, end, b"ilst")
    if keys is None or items is None:
        return None
    f.seek(keys[0])
    table = f.read(min(keys[1] - keys[0], _METADATA_LIMIT))
    position, number = 8, 0  # after version/flags and the number of keys
    for index in range(1, int.from_bytes(table[4:8], "big") + 1):
        size = int.from_bytes(table[position : position + 4], "big")
        if size < 8 or position + size > len(table):
            return None
        if table[position + 8 : position + size] == _APPLE_CREATION_DATE:
            number = index
            break
        position += size
    # In ilst, each box's type is the number of its key.
    value = _child(f, *items, number.to_bytes(4, "big"), b"data") if number else None
    if value is None:
        return None
    f.seek(value[0] + 8)  # after the value's type and locale
    text = f.read(max(0, min(value[1] - value[0] - 8, 19))).decode("ascii")
    # The wall time where it was recorded; the zone offset after it is left off.
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")


def apple_creation_date(path: str | Path) -> datetime.datetime | None:
    """The recording time an Apple device stored in the video, or None."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            end = f.tell()
            moov = _child(f, 0, end, b"moov")
            if moov is None:
                return None
            for where in ((b"meta",), (b"udta", b"meta")):
                meta = _child(f, *moov, *where)
                found = _apple_date_in(f, *meta) if meta else None
                if found:
                    return found
    except (OSError, ValueError, OverflowError, struct.error):
        return None
    return None


def _movie_header_date(path: str | Path) -> datetime.datetime | None:
    """The creation time in the movie header, in this computer's local time, or None."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            end = f.tell()
            for kind, start, stop in _boxes(f, 0, end):
                if kind != b"moov":
                    continue
                for inner, payload, _ in _boxes(f, start, stop):
                    if inner != b"mvhd":
                        continue
                    f.seek(payload)
                    version = f.read(4)[0]
                    raw = f.read(8 if version == 1 else 4)
                    seconds = int.from_bytes(raw, "big")
                    if seconds <= _MAC_EPOCH_OFFSET:  # not set
                        return None
                    return datetime.datetime.fromtimestamp(seconds - _MAC_EPOCH_OFFSET)
    except (OSError, ValueError, IndexError, OverflowError, struct.error):
        return None
    return None


def recorded_at(path: str | Path) -> datetime.datetime | None:
    """The recording time in local time (as photos' capture dates are), or None."""
    return apple_creation_date(path) or _movie_header_date(path)
