"""Recording dates of videos, on synthetic MP4/QuickTime boxes."""

from __future__ import annotations

import datetime
import struct
from pathlib import Path

import pytest

from app.video import recorded_at

_MAC_EPOCH_OFFSET = 2082844800
SAVED = datetime.datetime(2026, 10, 18, 21, 21, 10)
RECORDED = datetime.datetime(2025, 12, 7, 17, 59, 45)
KEY = b"com.apple.quicktime.creationdate"


def box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def mvhd(when: datetime.datetime = SAVED) -> bytes:
    seconds = int(when.timestamp()) + _MAC_EPOCH_OFFSET
    return box(b"mvhd", b"\0\0\0\0" + struct.pack(">I", seconds) + bytes(92))


def meta(value: bytes = b"2025-12-07T17:59:45+01:00", key: bytes = KEY, full_box: bool = False) -> bytes:
    names = [b"com.apple.quicktime.make", key]
    keys = box(b"keys", struct.pack(">II", 0, len(names)) + b"".join(box(b"mdta", n) for n in names))
    values = [b"Apple", value]
    ilst = box(b"ilst", b"".join(
        box(struct.pack(">I", i), box(b"data", struct.pack(">II", 1, 0) + v)) for i, v in enumerate(values, 1)))
    version = b"\0\0\0\0" if full_box else b""
    return box(b"meta", version + box(b"hdlr", bytes(24)) + keys + ilst)


def movie(path: Path, *children: bytes) -> Path:
    path.write_bytes(box(b"ftyp", b"qt  " + bytes(8)) + box(b"moov", b"".join(children)) + box(b"mdat", bytes(32)))
    return path


@pytest.mark.parametrize("children", [
    (mvhd(), meta()),
    (mvhd(), meta(full_box=True)),
    (meta(), mvhd()),
    (mvhd(), box(b"udta", meta(full_box=True))),
    (mvhd(), meta(b"2025-12-07T17:59:45-0800")),  # the wall time, whatever the offset
    (meta(),),  # no movie header at all
])
def test_the_apple_date_wins_over_the_movie_header(tmp_path: Path, children):
    assert recorded_at(movie(tmp_path / "clip.mov", *children)) == RECORDED


@pytest.mark.parametrize("extra", [
    b"",
    meta(key=b"com.apple.quicktime.software"),
    meta(b""),
    meta(b"yesterday, about noon"),
    meta(b"2025-13-45T99:00:00+01:00"),
    meta(b"\xff\xfe" * 12),
    box(b"meta", b""),
    box(b"meta", box(b"keys", b"\0\0\0\0\xff\xff\xff\xff\0\0\0\0")),
    box(b"meta", box(b"keys", struct.pack(">II", 0, 1) + box(b"mdta", KEY))),  # no values
    struct.pack(">I4s", 5000, b"meta") + b"cut off",
    struct.pack(">I4s", 1, b"meta"),  # 64-bit size missing
])
def test_without_a_usable_apple_date_the_movie_header_counts(tmp_path: Path, extra):
    assert recorded_at(movie(tmp_path / "clip.mp4", mvhd(), extra)) == SAVED


def test_no_date_at_all(tmp_path: Path):
    assert recorded_at(movie(tmp_path / "empty.mp4")) is None
    (tmp_path / "junk.mp4").write_bytes(b"not a movie")
    assert recorded_at(tmp_path / "junk.mp4") is None
    assert recorded_at(tmp_path / "gone.mp4") is None


def test_repair_changes_only_videos_with_another_apple_date(tmp_path: Path, app_config, snapshot_dir, monkeypatch):
    from sqlalchemy import select

    from app import capture_dates
    from app.db.models import Photo
    from app.db.session import session_scope

    clips = tmp_path / "clips"
    clips.mkdir()
    movie(clips / "resaved.mov", mvhd(), meta())
    movie(clips / "right.mov", mvhd(), meta())
    movie(clips / "plain.mp4", mvhd())
    movie(clips / "unplugged.mov", mvhd(), meta())
    movie(clips / "photo.jpg", mvhd(), meta())  # not a video by its name: not looked at
    dates = {"resaved.mov": SAVED, "right.mov": RECORDED, "plain.mp4": SAVED, "unplugged.mov": SAVED,
             "photo.jpg": SAVED, "gone.mov": SAVED}
    with session_scope() as session:
        for name, date in dates.items():
            session.add(Photo(path=str(clips / name), filename=name, directory=str(clips),
                              extension=Path(name).suffix, file_size=1, capture_date=date))
    monkeypatch.setattr(capture_dates, "volume_connected", lambda path: "unplugged" not in path)
    files = snapshot_dir(clips)

    def stored() -> dict:
        with session_scope() as session:
            return dict(session.execute(select(Photo.filename, Photo.capture_date)).all())

    with session_scope() as session:
        preview = capture_dates.repair_video_dates(session)  # a dry run unless told otherwise
    assert stored() == dates
    with session_scope() as session:
        counts = capture_dates.repair_video_dates(session, dry_run=False)
    assert counts == preview == {
        "checked": 5, "changed": 1, "other_year": 1, "other_day": 0, "other_time": 0, "had_no_date": 0,
        "already_right": 1, "no_apple_date": 1, "unreadable": 1, "drive_not_connected": 1}
    assert stored() == {**dates, "resaved.mov": RECORDED}
    assert snapshot_dir(clips) == files
