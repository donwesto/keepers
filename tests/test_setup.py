"""The first-run setup screen (/setup, app/api/routes_setup.py, app/first_run.py)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import content_models, face_models, first_run, people_model, rotation_model, storage
from app.config import AppConfig, get_config
from app.scanner.job_manager import scan_controller


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    """A fresh, empty data folder: what a first start sees."""
    folder = (tmp_path / "app_support").resolve()
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(folder))
    return folder


@pytest.fixture
def no_network(monkeypatch):
    """Every model download fails loudly unless a test replaces it: nothing goes online."""
    def refuse(*_args, **_kwargs):
        raise AssertionError("a model was downloaded that wasn't ticked")

    for module in (rotation_model, face_models, content_models, people_model):
        monkeypatch.setattr(module, "download", refuse)


def _client():
    from app.main import app

    return TestClient(app)


def _wait_downloads() -> dict:
    deadline = time.time() + 10
    while first_run.downloads.is_running() and time.time() < deadline:
        time.sleep(0.02)
    return first_run.downloads.status()


def test_a_fresh_data_folder_opens_the_setup_screen_first(home: Path, no_network):
    with _client() as client:
        page = client.get("/", follow_redirects=False)
        assert page.status_code == 303 and page.headers["location"] == "/setup"
        setup_page = client.get("/setup")
        assert setup_page.status_code == 200 and "js/setup.js" in setup_page.text
        status = client.get("/api/setup").json()
        assert status["setup_done"] is False
        assert status["data_dir"] == str(home) and status["is_default"]
        assert [f["key"] for f in status["features"]] == ["rotation", "faces", "content", "people"]
        assert all(not f["ready"] and f["size"] > 0 and f["blurb"] for f in status["features"])
        # The other pages still open (the setup screen only stands in front of the library).
        assert client.get("/training").status_code == 200


def test_finishing_setup_is_remembered_and_the_library_opens(home: Path, no_network):
    with _client() as client:
        assert client.post("/api/setup/complete").json() == {"setup_done": True}
        assert client.get("/", follow_redirects=False).status_code == 200
    assert json.loads((home / "config.json").read_text())["setup_done"] is True
    # Reopening it from Tools still works and changes nothing.
    with _client() as client:
        assert client.get("/", follow_redirects=False).status_code == 200
        assert client.get("/setup").status_code == 200
        assert client.get("/api/setup").json()["setup_done"] is True


def test_existing_installs_never_see_the_setup_screen(home: Path, no_network):
    # A config written before the setup screen existed has no setup_done key.
    config = AppConfig(app_support_dir=str(home))
    config.save()
    raw = json.loads(config.config_path.read_text())
    raw.pop("setup_done")
    config.config_path.write_text(json.dumps(raw))
    assert get_config().setup_done is True
    with _client() as client:
        assert client.get("/", follow_redirects=False).status_code == 200


def test_a_database_without_config_is_not_a_first_start(home: Path):
    home.mkdir(parents=True)
    (home / "keepers.db").write_bytes(b"")
    assert AppConfig.load(home).setup_done is True
    assert AppConfig.load(home.parent / "brand_new").setup_done is False


def test_only_the_ticked_models_are_downloaded_with_progress_and_errors(home: Path, no_network, monkeypatch):
    installed: set[str] = set()

    def fake_rotation(config, progress=lambda d, t: None, **_kwargs):
        progress(rotation_model.MODEL_SIZE // 2, rotation_model.MODEL_SIZE)
        installed.add("rotation")

    def offline(config, progress=lambda d, t: None):
        raise OSError("network is unreachable")

    monkeypatch.setattr(rotation_model, "download", fake_rotation)
    monkeypatch.setattr(rotation_model, "is_ready", lambda config: "rotation" in installed)
    monkeypatch.setattr(face_models, "download", offline)
    # content_models.download stays the refusing stand-in: it isn't ticked.

    with _client() as client:
        started = client.post("/api/setup/models", json={"features": ["rotation", "faces"]})
        assert started.status_code == 200
        status = _wait_downloads()
        assert status["state"] == "failed"
        items = {i["key"]: i for i in status["items"]}
        assert set(items) == {"rotation", "faces"}
        assert items["rotation"]["state"] == "done"
        assert items["rotation"]["done_bytes"] == items["rotation"]["total_bytes"] == rotation_model.MODEL_SIZE
        assert items["faces"]["state"] == "failed" and "unreachable" in items["faces"]["error"]
        features = {f["key"]: f for f in client.get("/api/setup").json()["features"]}
        assert features["rotation"]["ready"] and not features["faces"]["ready"]

        # Ticking something already installed downloads nothing.
        again = client.post("/api/setup/models", json={"features": ["rotation"]}).json()
        assert again["state"] == "done" and again["items"] == []

        assert client.post("/api/setup/models", json={"features": ["everything"]}).status_code == 400


def test_content_models_describe_the_library_once_downloaded(home: Path, no_network, monkeypatch):
    started = []
    monkeypatch.setattr(content_models, "download", lambda config, progress=None: None)
    from app.scanner import content_job

    monkeypatch.setattr(content_job.content_controller, "start", lambda config, roots, download=False: started.append(roots))
    with _client() as client:
        client.post("/api/setup/models", json={"features": ["content"]})
        assert _wait_downloads()["state"] == "done"
    assert started == [[]]  # the (still empty) library is described, as the Content button does


def test_choosing_another_data_folder_reuses_the_move_and_keeps_the_choice(home: Path, tmp_path: Path, no_network):
    target = (tmp_path / "Bigger drive" / "Photo data").resolve()
    with _client() as client:
        check = client.post("/api/storage/move/check", json={"folder": str(target)}).json()
        assert check["ok"] and check["target"] == str(target)
        assert client.post("/api/storage/move/start", json={"folder": str(target)}).status_code == 200
        deadline = time.time() + 30
        while storage.is_running() and time.time() < deadline:
            time.sleep(0.02)
        assert storage.job_status()["state"] == "done"
        status = client.get("/api/setup").json()
        assert status["data_dir"] == str(target) and not status["is_default"]
        assert status["setup_done"] is False  # still on the setup screen
        client.post("/api/setup/complete")
    assert json.loads((target / "config.json").read_text())["setup_done"] is True
    assert get_config().app_support_path == target


def test_first_photo_folder_is_checked_added_and_scanned_read_only(home: Path, source_dir: Path, snapshot_dir, no_network):
    before = snapshot_dir(source_dir)
    with _client() as client:
        missing = client.post("/api/setup/folder/check", json={"path": str(source_dir / "nope")}).json()
        assert not missing["ok"] and "no folder" in missing["problems"][0]
        own_data = client.post("/api/setup/folder/check", json={"path": str(home.parent)}).json()
        assert not own_data["ok"] and "app's own data" in own_data["problems"][0]
        inside = client.post("/api/setup/folder/check", json={"path": str(home / "thumbnails")}).json()
        assert not inside["ok"]
        ok = client.post("/api/setup/folder/check", json={"path": str(source_dir)}).json()
        assert ok == {"path": str(source_dir.resolve()), "ok": True, "problems": []}

        # What the last step does: the library's own source-folder and scan API.
        client.post("/api/source-directories", json={"path": ok["path"]})
        assert client.post("/api/scan", json={"root_path": ok["path"]}).status_code == 200
        deadline = time.time() + 60
        while scan_controller.is_running() and time.time() < deadline:
            time.sleep(0.05)
        client.post("/api/setup/complete")
        assert client.get("/api/setup").json()["source_directories"] == [ok["path"]]
        assert client.get("/api/photos").status_code == 200
    assert snapshot_dir(source_dir) == before  # the photos were only read


def test_rotation_and_face_downloads_report_progress_and_still_check_the_fingerprint(app_config: AppConfig, monkeypatch):
    import io

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    payload = b"x" * (3 << 20)
    monkeypatch.setattr("urllib.request.urlopen", lambda url, timeout=60: FakeResponse(payload))
    for download in (rotation_model.download, face_models.download, people_model.download):
        seen: list[tuple[int, int]] = []
        with pytest.raises(ValueError, match="fingerprint"):
            download(app_config, progress=lambda done, total: seen.append((done, total)))
        assert [done for done, _ in seen][-1] >= len(payload) and len(seen) == 3  # one call per 1 MB read
    assert not rotation_model.is_ready(app_config) and not face_models.is_ready(app_config)
    assert not people_model.is_ready(app_config)
