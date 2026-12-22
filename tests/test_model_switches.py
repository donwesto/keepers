"""Tools → Models: models turned off for a data folder are saved in its config.json, are
never started (after a scan, from a route, by retraining) and are marked on the pages.
Nothing here runs or downloads a real model."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import content_models, face_models, model_switches, people_model, rotation_model, training
from app.config import AppConfig
from app.scanner import blur_job, job_manager
from app.scanner.content_job import content_controller
from app.scanner.face_job import face_controller
from app.scanner.rotation_job import rotation_controller


def test_all_on_by_default_and_old_config_files_load_with_it(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"source_directories": []}))
    config = AppConfig.load(tmp_path)
    assert config.disabled_models == []
    assert model_switches.off_keys(config) == []


def test_switches_are_saved_and_survive_a_reload(tmp_path):
    config = AppConfig.load(tmp_path)
    model_switches.set_switches(config, {"faces": False, "rotation": False})
    model_switches.set_switches(config, {"rotation": True})
    again = AppConfig.load(tmp_path)
    assert again.disabled_models == ["faces"]
    assert not model_switches.enabled(again, "faces")
    assert model_switches.enabled(again, "rotation")


def test_unknown_model_changes_nothing(tmp_path):
    config = AppConfig.load(tmp_path)
    with pytest.raises(KeyError):
        model_switches.set_switches(config, {"faces": False, "nope": False})
    assert AppConfig.load(tmp_path).disabled_models == []


def test_a_damaged_value_counts_as_all_on(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"disabled_models": "faces"}))
    assert AppConfig.load(tmp_path).disabled_models == []


def test_keywords_are_off_while_content_search_is():
    config = AppConfig(disabled_models=["content"])
    assert model_switches.switched_on(config, "keywords")
    assert not model_switches.enabled(config, "keywords")
    assert model_switches.off_keys(config) == ["content", "keywords"]


@pytest.mark.parametrize("controller, key", [
    (rotation_controller, "rotation"), (blur_job.blur_controller, "blur"),
    (face_controller, "faces"), (content_controller, "content"),
])
def test_a_check_that_is_off_never_starts(controller, key, tmp_path):
    config = AppConfig(app_support_dir=str(tmp_path), disabled_models=[key])
    with pytest.raises(model_switches.ModelOff):
        controller.start(config, [])
    assert not controller.is_running()


def test_the_scan_starts_only_the_checks_that_are_on(monkeypatch, tmp_path):
    for module in (rotation_model, face_models, content_models):
        monkeypatch.setattr(module, "is_ready", lambda config: True)
    monkeypatch.setattr(blur_job, "is_trained", lambda config: True)
    started = []
    for name, controller in (("rotation", rotation_controller), ("blur", blur_job.blur_controller),
                             ("faces", face_controller), ("content", content_controller)):
        monkeypatch.setattr(controller, "start", lambda *a, _n=name, **k: started.append(_n))
        monkeypatch.setattr(controller, "is_running", lambda: False)
    config = AppConfig(app_support_dir=str(tmp_path), disabled_models=["rotation", "faces"])
    manager = job_manager.ScanController
    manager._start_rotation_check(config)
    manager._start_blur_check(config)
    manager._start_face_search(config, str(tmp_path))
    manager._start_content_indexing(config)
    assert started == ["blur", "content"]


def test_retraining_a_model_that_is_off(monkeypatch):
    config = AppConfig(disabled_models=["keywords"])
    monkeypatch.setattr(training, "keywords_retrain", lambda config: pytest.fail("must not retrain"))
    with pytest.raises(model_switches.ModelOff):
        training.retrain(config, None, [], "keywords")
    training.retrain(config, None, [], "keywords", forced=False)  # automatic: quietly left alone


def test_people_outlines_are_not_used_when_off(monkeypatch):
    monkeypatch.setattr(people_model, "is_ready", lambda config: True)
    assert people_model.outliner(AppConfig(disabled_models=["people"])) is None


def test_models_endpoint_and_pages(app_config, monkeypatch):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", app_config.app_support_dir)
    from app.main import create_app

    with TestClient(create_app()) as client:
        answer = client.get("/api/models").json()
        assert answer["off"] == []
        assert [m["key"] for m in answer["models"]] == ["rotation", "blur", "faces", "content", "keywords", "people"]

        answer = client.post("/api/models", json={"switches": {"faces": False, "content": False}}).json()
        assert answer["off"] == ["faces", "content", "keywords"]
        assert client.post("/api/models", json={"switches": {"bogus": False}}).status_code == 400
        assert AppConfig.load(app_config.app_support_path).disabled_models == ["faces", "content"]  # persisted

        assert client.get("/api/faces/status").json()["enabled"] is False
        assert client.get("/api/content/status").json()["enabled"] is False
        assert client.get("/api/rotation/status").json()["enabled"] is True
        assert client.get("/api/training/keywords/status").json()["enabled"] is False
        assert client.post("/api/faces/find").status_code == 409
        assert "turned off" in client.post("/api/content/index").json()["detail"]
        assert client.post("/api/training/keywords/retrain").status_code == 409

        page = client.get("/").text
        assert 'class="model-off-faces model-off-content model-off-keywords"' in page
        assert 'id="models-btn"' in page

    # A restart reads the setting back.
    with TestClient(create_app()) as client:
        assert client.get("/api/models").json()["off"] == ["faces", "content", "keywords"]
