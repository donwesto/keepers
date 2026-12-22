"""Videos in the library, and a still from a video (app/video.py, app/video_still.py)."""

from __future__ import annotations

import base64
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import video_still
from app.config import AppConfig
from app.db.models import Photo
from app.db.session import init_engine, session_scope
from app.scanner.discovery import discover_images
from app.scanner.pipeline import process_file

W, H, FRAMES, FPS = 800, 600, 36, 30
PAD = 24          # the scene is this much larger on each side than a frame: room to shake
SIGN = (500, 130, 560, 210)      # x0, y0, x1, y1 in scene coordinates: never moves
PARKED = (120, 120, 220, 220)    # there for the first 24 frames, then gone
WALKER_W, WALKER_Y = 90, (300, 560)


def _scene() -> np.ndarray:
    """A textured scene, so frames can be lined up and errors show."""
    rng = np.random.default_rng(7)
    small = rng.integers(40, 220, (H // 20 + 4, W // 20 + 4, 3)).astype(np.uint8)
    scene = cv2.resize(small, (W + 2 * PAD, H + 2 * PAD), interpolation=cv2.INTER_CUBIC)
    for k in range(40):
        x, y = int(rng.integers(0, W)), int(rng.integers(0, H))
        cv2.circle(scene, (x, y), int(rng.integers(6, 30)), tuple(int(c) for c in rng.integers(0, 255, 3)), -1)
    x0, y0, x1, y1 = SIGN
    cv2.rectangle(scene, (x0, y0), (x1, y1), (30, 30, 230), -1)
    return scene


def _shift(k: int) -> tuple[int, int]:
    rng = np.random.default_rng(100 + k)
    return PAD + int(rng.integers(-4, 5)), PAD + int(rng.integers(-4, 5))


def _walker_x(k: int) -> int:  # scene coordinates
    return 40 + k * 20


def _frame(scene: np.ndarray, k: int) -> np.ndarray:
    dx, dy = _shift(k)
    frame = scene[dy:dy + H, dx:dx + W].copy()
    if k < 24:
        x0, y0, x1, y1 = PARKED
        cv2.rectangle(frame, (x0 - dx, y0 - dy), (x1 - dx, y1 - dy), (200, 60, 200), -1)
    x = _walker_x(k)
    cv2.rectangle(frame, (x - dx, WALKER_Y[0] - dy), (x + WALKER_W - dx, WALKER_Y[1] - dy), (40, 170, 40), -1)
    if k in (8, 9):  # a speck in the sign, as codec noise leaves: no reason to see the sign as leaving
        cx, cy = (SIGN[0] + SIGN[2]) // 2 - dx, (SIGN[1] + SIGN[3]) // 2 - dy
        frame[cy - 1:cy + 2, cx - 1:cx + 2] = 255
    return frame


@pytest.fixture(scope="module")
def clip(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("clips")
    path = folder / "walk.mp4"
    scene = _scene()
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    for k in range(FRAMES):
        writer.write(_frame(scene, k))
    writer.release()
    cv2.imwrite(str(folder / "scene.png"), scene)
    return path


@pytest.fixture(autouse=True)
def fresh_engine(tmp_path, monkeypatch):
    """Each test prepares its clip itself and writes results to its own folder."""
    monkeypatch.setattr(video_still, "temp_dir", lambda: tmp_path / "still-results")
    monkeypatch.setattr(video_still, "_prepared", None)


def _truth(clip: Path, frame_index: int) -> np.ndarray:
    """What the base frame shows without the walker and the parked block (RGB)."""
    scene = cv2.imread(str(clip.with_name("scene.png")))
    dx, dy = _shift(frame_index)
    return cv2.cvtColor(scene[dy:dy + H, dx:dx + W], cv2.COLOR_BGR2RGB)


def _result(report: dict, name: str = "result.png") -> np.ndarray:
    image = cv2.imread(str(video_still.temp_dir() / report["run"] / name), cv2.IMREAD_UNCHANGED)
    return cv2.cvtColor(image, cv2.COLOR_BGRA2RGBA if image.shape[2] == 4 else cv2.COLOR_BGR2RGB)


WALKER_RGB = np.array([40, 170, 40])


def _walker_left(rgb: np.ndarray, truth: np.ndarray) -> np.ndarray:
    """Pixels in the walker's colour where the scene itself isn't."""
    near = lambda a: np.abs(a[..., :3].astype(int) - WALKER_RGB).max(axis=-1) < 30
    return near(rgb) & ~near(truth)


def _box_in_base(box, frame_index: int, prepared, grow: int = 0) -> np.ndarray:
    """A scene box as a mask over the base frame, at working size."""
    dx, dy = _shift(frame_index)
    s = 1 / prepared.scale
    w, h = prepared.work_size
    x0, y0, x1, y1 = box
    mask = np.zeros((h, w), bool)
    mask[max(0, int((y0 - dy - grow) * s)):int((y1 - dy + grow) * s), max(0, int((x0 - dx - grow) * s)):int((x1 - dx + grow) * s)] = True
    return mask


# --- the engine -----------------------------------------------------------------------------

def test_frames_are_read_and_lined_up(clip: Path):
    prepared = video_still.prepare(str(clip))
    assert prepared.width == W and prepared.height == H
    assert len(prepared.frames) == min(video_still.SAMPLE_FRAMES, FRAMES)
    assert prepared.work_size == (640, 480) and prepared.scale == pytest.approx(1.25)
    assert all(video_still._usable(prepared))
    # The shake was found: a point of the reference frame lies, in frame k, shifted by the
    # difference of the two crops out of the scene.
    ref = prepared.indices[len(prepared.indices) // 2]
    for k, index in enumerate(prepared.indices):
        expected = np.subtract(_shift(ref), _shift(index)) / prepared.scale
        assert prepared.to_frame[k][:2, 2] == pytest.approx(expected, abs=0.75)


def test_what_passes_through_is_replaced_by_the_background(clip: Path):
    prepared = video_still.prepare(str(clip))
    base = next(k for k, i in enumerate(prepared.indices) if i >= 26)  # the parked block is gone
    report = video_still.compose(str(clip), base)
    result = _result(report)
    truth = _truth(clip, prepared.indices[base])
    assert report["uncoveredPixels"] == 0 and report["crop"] is None
    assert any(f["role"] == "donor" for f in report["frames"])
    dx, dy = _shift(prepared.indices[base])
    x = _walker_x(prepared.indices[base]) - dx
    region = (slice(WALKER_Y[0] - dy, WALKER_Y[1] - dy), slice(max(0, x), x + WALKER_W))
    assert _walker_left(result[region], truth[region]).mean() < 0.01  # the walker is gone
    assert np.abs(result[region].astype(int) - truth[region].astype(int)).mean() < 12
    # Everything else is the base frame's own picture.
    assert report["replacedShare"] < 0.12


def test_painting_removes_what_stays_put_using_frames_where_it_is_gone(clip: Path):
    prepared = video_still.prepare(str(clip))
    base = next(k for k, i in enumerate(prepared.indices) if i >= 6)   # the parked block is there
    index = prepared.indices[base]
    add = _box_in_base(PARKED, index, prepared, grow=10)
    report = video_still.compose(str(clip), base, add=add)
    result = _result(report)
    truth = _truth(clip, index)
    dx, dy = _shift(index)
    x0, y0, x1, y1 = PARKED
    region = (slice(y0 - dy + 6, y1 - dy - 6), slice(x0 - dx + 6, x1 - dx - 6))
    assert report["uncoveredPixels"] == 0
    assert report["paintedShare"] > 0
    assert np.abs(result[region].astype(int) - truth[region].astype(int)).mean() < 12


def test_a_painted_spot_no_frame_shows_free_stays_a_gap_and_is_cropped_away(clip: Path):
    prepared = video_still.prepare(str(clip))
    base = next(k for k, i in enumerate(prepared.indices) if i >= 26)
    index = prepared.indices[base]
    add = _box_in_base(SIGN, index, prepared, grow=8)
    report = video_still.compose(str(clip), base, add=add)
    rgba = _result(report)
    assert rgba.shape == (H, W, 4)
    assert report["uncoveredPixels"] == int((rgba[..., 3] == 0).sum()) > 0
    dx, dy = _shift(index)
    x0, y0, x1, y1 = SIGN
    assert (rgba[y0 - dy + 5:y1 - dy - 5, x0 - dx + 5:x1 - dx - 5, 3] == 0).all()
    crop = report["crop"]
    inside = rgba[crop["y"]:crop["y"] + crop["height"], crop["x"]:crop["x"] + crop["width"], 3]
    assert (inside == 255).all() and crop["width"] * crop["height"] > 0.3 * W * H
    assert _result(report, "crop.png").shape[:2] == (crop["height"], crop["width"])
    near = (slice(y0 - dy - 30, y1 - dy + 30), slice(x0 - dx - 30, x1 - dx + 30))
    shown = rgba[near][..., 3] > 0
    assert (_walker_left(rgba[near], _truth(clip, index)[near]) & shown).sum() == 0  # not copied in


def test_a_clicked_thing_no_frame_shows_free_stays_whole_instead_of_a_gap(clip: Path):
    # Clicked on the page (whole=True): better as recorded than a hole or a half.
    prepared = video_still.prepare(str(clip))
    base = next(k for k, i in enumerate(prepared.indices) if i >= 26)
    index = prepared.indices[base]
    add = _box_in_base(SIGN, index, prepared, grow=8)
    report = video_still.compose(str(clip), base, add=add, whole=True)
    assert report["uncoveredPixels"] == 0 and report["crop"] is None
    dx, dy = _shift(index)
    x0, y0, x1, y1 = SIGN
    region = (slice(y0 - dy + 5, y1 - dy - 5), slice(x0 - dx + 5, x1 - dx - 5))
    truth = _truth(clip, index)
    assert np.abs(_result(report)[region].astype(int) - truth[region].astype(int)).mean() < 8  # still there
    ids = _things(report)
    at = ids[int((y0 + y1) / 2 / prepared.scale - dy / prepared.scale), int((x0 + x1) / 2 / prepared.scale - dx / prepared.scale)]
    sign = next(t for t in report["things"] if t["id"] == at)
    assert sign["blocked"] and not sign["removed"]


def test_painting_keep_leaves_a_moving_thing_in_place(clip: Path):
    prepared = video_still.prepare(str(clip))
    base = next(k for k, i in enumerate(prepared.indices) if i >= 26)
    index = prepared.indices[base]
    walker = (_walker_x(index), WALKER_Y[0], _walker_x(index) + WALKER_W, WALKER_Y[1])
    keep = _box_in_base(walker, index, prepared, grow=25)
    report = video_still.compose(str(clip), base, keep=keep)
    dx, dy = _shift(index)
    region = (slice(WALKER_Y[0] - dy, WALKER_Y[1] - dy), slice(walker[0] - dx, walker[2] - dx))
    assert _walker_left(_result(report)[region], _truth(clip, index)[region]).mean() > 0.9


def _things(report: dict) -> np.ndarray:
    return cv2.imread(str(video_still.temp_dir() / report["run"] / "things.png"), cv2.IMREAD_UNCHANGED)


def test_clicking_a_thing_keeps_it_and_clicking_again_brings_back_the_automatic_still(clip: Path):
    # What the page does on a click: the thing's shape from things.png goes into the keep
    # mask (it was removed) or the remove mask (it was kept).
    prepared = video_still.prepare(str(clip))
    base = next(k for k, i in enumerate(prepared.indices) if i >= 26)
    index = prepared.indices[base]
    dx, dy = _shift(index)
    x = _walker_x(index) - dx
    region = (slice(WALKER_Y[0] - dy, WALKER_Y[1] - dy), slice(max(0, x), x + WALKER_W))
    truth = _truth(clip, index)

    report = video_still.compose(str(clip), base)
    ids = _things(report)
    s = 1 / prepared.scale
    at = ids[int((WALKER_Y[0] + WALKER_Y[1]) / 2 * s - dy * s), int((x + WALKER_W / 2) * s)]
    walker = next(t for t in report["things"] if t["id"] == at)
    assert walker["removed"] and not walker["person"]
    assert all(t["removed"] for t in report["things"])  # only what is in front is offered
    assert len(report["things"]) == len({t["id"] for t in report["things"]}) == len(np.unique(ids)) - 1

    kept = video_still.compose(str(clip), base, keep=ids == at)
    assert _walker_left(_result(kept)[region], truth[region]).mean() > 0.9  # still there
    ids_kept = _things(kept)
    again = next(t for t in kept["things"] if t["id"] == ids_kept[ids == at][0])
    assert not again["removed"]

    back = video_still.compose(str(clip), base)
    assert _walker_left(_result(back)[region], truth[region]).mean() < 0.01


PARKED_BGR = np.array([200, 60, 200])


def _outline_parked(frames: list[np.ndarray]) -> list[np.ndarray]:
    """Stands in for the people model (app/people_model.py): the parked block is a person."""
    near = [(np.abs(f.astype(int) - PARKED_BGR).max(axis=-1) < 50).astype(np.uint8) for f in frames]
    return [cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8)) > 0 for m in near]  # whole shapes


def test_an_outlined_person_goes_even_where_most_frames_show_them(clip: Path):
    # The parked block is in two thirds of the frames: compared frame by frame it is the
    # background there, as someone walking along with the camera would be.
    prepared = video_still.prepare(str(clip))
    base = next(k for k, i in enumerate(prepared.indices) if i >= 6)
    index = prepared.indices[base]
    dx, dy = _shift(index)
    x0, y0, x1, y1 = PARKED
    region = (slice(y0 - dy + 6, y1 - dy - 6), slice(x0 - dx + 6, x1 - dx - 6))
    truth = _truth(clip, index)
    kept = _result(video_still.compose(str(clip), base))
    assert np.abs(kept[region].astype(int) - truth[region].astype(int)).mean() > 40  # still there

    prepared = video_still.current(str(clip), people=_outline_parked)  # read again, with outlines
    assert prepared.people is not None and prepared.prepare_ms["people"] >= 0
    assert prepared.indices[prepared.base] >= 24  # suggested: a frame without the person
    report = video_still.compose(str(clip), base)
    result = _result(report)
    assert report["uncoveredPixels"] == 0 and report["paintedShare"] == 0
    assert np.abs(result[region].astype(int) - truth[region].astype(int)).mean() < 12
    # The walker, passing through, still goes too.
    x = _walker_x(index) - dx
    walker = (slice(WALKER_Y[0] - dy, WALKER_Y[1] - dy), slice(max(0, x), x + WALKER_W))
    assert _walker_left(result[walker], truth[walker]).mean() < 0.01


def test_only_what_is_in_front_counts():
    # Someone close to the camera (tall) and a car's wheel just next to them go; someone
    # small in the distance stays.
    mark = np.zeros((300, 400), bool)
    mark[100:300, 150:200] = True     # in front: two thirds of the height
    mark[260:290, 205:215] = True     # a piece just beside it
    mark[50:70, 330:340] = True       # far off
    front = video_still._foreground(mark)
    assert front[150, 170] and front[270, 210]
    assert not front[60, 335]


def _texture(h: int, w: int, seed: int = 3) -> np.ndarray:
    """Paving-like: fine detail everywhere, so a shift shows."""
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (h // 6, w // 6, 3), dtype=np.uint8)
    return cv2.GaussianBlur(cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST), (0, 0), 1.2)


def test_a_copied_patch_is_lined_up_on_the_picture_around_it_and_takes_its_light():
    # The donor was lined up on the whole picture, but right here it is 14 px off (near
    # ground moving otherwise than far walls) and a little brighter.
    base = _texture(360, 420)
    shift = np.float32([[1, 0, 14], [0, 1, -9]])
    donor = cv2.warpAffine(base, shift, (420, 360), borderMode=cv2.BORDER_REFLECT)
    donor = np.clip(donor.astype(int) + 18, 0, 255).astype(np.uint8)
    where = np.zeros((360, 420), bool)
    cv2.circle(where.view(np.uint8), (210, 180), 70, 1, -1)
    out = np.zeros_like(base)
    gray = cv2.cvtColor(base, cv2.COLOR_RGB2GRAY).astype(np.float32)
    video_still._copy_patches(donor, np.eye(3), where, where, base, gray, out, 1.0)
    error = np.abs(out[where].astype(int) - base[where].astype(int)).mean()
    unaligned = np.abs(donor[where].astype(int) - base[where].astype(int)).mean()
    assert unaligned > 30 and error < 6


def test_the_largest_rectangle_without_gaps():
    free = np.ones((10, 12), bool)
    free[2:5, 7:9] = False
    x, y, w, h = video_still._largest_rectangle(free)
    assert (w * h) == 70 and free[y:y + h, x:x + w].all()  # all rows, left of the hole


# --- the library and the page -----------------------------------------------------------------

@pytest.fixture
def library(tmp_path: Path, monkeypatch, clip: Path, source_dir: Path) -> AppConfig:
    home = tmp_path / "app_support"
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(home))  # never the real app data
    (source_dir / clip.name).write_bytes(clip.read_bytes())
    config = AppConfig(app_support_dir=str(home), source_directories=[str(source_dir)], setup_done=True)
    config.ensure_dirs()
    config.save()
    init_engine(config.db_path)
    for found in discover_images(str(source_dir)):
        with session_scope() as session:
            process_file(session, config, found)
    return config


def test_a_video_is_listed_but_never_analysed_like_a_photo(library: AppConfig, source_dir: Path):
    with session_scope() as session:
        video = session.execute(select(Photo).where(Photo.extension == ".mp4")).scalar_one()
        assert video.scan_status == "VIDEO"
        assert (video.width, video.height) == (W, H)
        assert video.video_duration == pytest.approx(FRAMES / FPS, abs=0.05)
        assert video.quality_analysis is None and video.effective_quality_label == "UNCLASSIFIED"
        assert video.sha256 and Path(video.thumbnail_path).is_file()
    for found in discover_images(str(source_dir)):  # a second scan leaves it alone
        if found.extension == ".mp4":
            with session_scope() as session:
                assert process_file(session, library, found) == "skipped"


def test_the_library_api_shows_and_plays_the_video(library: AppConfig, clip: Path):
    from app.main import create_app
    with TestClient(create_app()) as client:
        photos = client.get("/api/photos", params={"page_size": 100}).json()["photos"]
        video = next(p for p in photos if p["extension"] == ".mp4")
        assert video["is_video"] and video["preview_url"] is None
        assert video["video_duration"] == pytest.approx(FRAMES / FPS, abs=0.05)
        assert client.get(video["thumbnail_url"]).status_code == 200
        part = client.get(video["video_url"], headers={"Range": "bytes=0-99"})
        assert part.status_code == 206 and len(part.content) == 100
        stats = client.get("/api/photos/stats").json()
        assert stats["pending"] == 0  # a video doesn't count as waiting to be analysed
        photo = next(p for p in photos if p["extension"] != ".mp4")
        assert client.get(f"/api/photos/{photo['id']}/video").status_code == 404


def test_the_still_page_makes_a_still(library: AppConfig, clip: Path, source_dir: Path):
    from app.main import create_app
    with TestClient(create_app()) as client:
        video = next(p for p in client.get("/api/photos", params={"page_size": 100}).json()["photos"]
                     if p["is_video"])
        page = client.get(f"/video-still/{video['id']}")
        assert page.status_code == 200 and "walk.mp4" in page.text
        prepared = client.post(f"/api/video-still/{video['id']}/prepare", json={}).json()
        assert prepared["width"] == W and len(prepared["frames"]) == video_still.SAMPLE_FRAMES
        # The people model isn't set up here: offered, not used, and nothing is downloaded.
        assert prepared["people"]["ready"] is False and prepared["people"]["used"] is False
        assert prepared["people"]["size"] > 0 and "Apache" in prepared["people"]["source"]
        assert client.get("/api/video-still/people-model").json()["ready"] is False
        assert client.get(prepared["frames"][0]["url"]).headers["content-type"] == "image/jpeg"

        w, h = prepared["work"]
        add = np.zeros((h, w, 4), np.uint8)
        add[10:40, 10:40, 3] = 255
        data_url = "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", add)[1].tobytes()).decode()
        report = client.post(f"/api/video-still/{video['id']}/compose",
                             json={"base": prepared["base"], "add": data_url}).json()
        assert report["paintedShare"] > 0
        saved = client.get(report["downloads"]["result"])
        assert saved.status_code == 200 and saved.headers["content-type"] == "image/png"
        assert "attachment" in saved.headers["content-disposition"]
        assert client.get(report["files"]["map.jpg"]).status_code == 200
        things = client.get(report["files"]["things.png"])  # what the page lets you click
        assert things.status_code == 200 and things.headers["content-type"] == "image/png"
        ids = cv2.imdecode(np.frombuffer(things.content, np.uint8), cv2.IMREAD_UNCHANGED)
        assert ids.shape == (h, w) and ids.max() == len(report["things"]) > 0
        assert {"id", "removed", "person", "box", "share"} <= set(report["things"][0])
        assert "vs-things" in page.text and 'id="vs-paint"' not in page.text  # select, no brush

        # Save puts the still next to the video, as a new file each time, and in the library
        # ("partial": the painted corner has a gap no frame fills).
        video_bytes = (source_dir / "walk.mp4").read_bytes()
        (source_dir / "walk_partial.png").write_bytes(b"someone else's file")
        first = client.post(f"/api/video-still/{video['id']}/save", json={"run": report["run"]}).json()
        second = client.post(f"/api/video-still/{video['id']}/save", json={"run": report["run"]}).json()
        assert (first["filename"], second["filename"]) == ("walk_partial 2.png", "walk_partial 3.png")
        assert Path(first["path"]).parent == source_dir.resolve() or Path(first["path"]).parent == source_dir
        assert (source_dir / "walk_partial.png").read_bytes() == b"someone else's file"  # never replaced
        assert (source_dir / "walk.mp4").read_bytes() == video_bytes
        assert cv2.imread(first["path"]).shape[:2] == (H, W)
        assert first["inLibrary"]
        names = {p["filename"] for p in client.get("/api/photos", params={"page_size": 100}).json()["photos"]}
        assert "walk_partial 2.png" in names
        assert client.post(f"/api/video-still/{video['id']}/save",
                           json={"run": "0" * 32}).status_code == 404
        assert client.post(f"/api/video-still/{video['id']}/save",
                           json={"run": report["run"], "which": "../map"}).status_code == 422
        assert client.get(f"/api/video-still/runs/{'0' * 32}/result.png").status_code == 404
        assert client.get(f"/api/video-still/runs/{report['run']}/../../etc").status_code == 404

        photo = next(p for p in client.get("/api/photos", params={"page_size": 100}).json()["photos"]
                     if not p["is_video"])
        assert client.post(f"/api/video-still/{photo['id']}/prepare", json={}).status_code == 404
