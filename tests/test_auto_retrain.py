"""Automatic retraining in the training center: off by default, or after 20 / 40 / 60 new
answers; "Retrain now" always works. Nothing here trains a real model."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import training
from app.config import AppConfig
from app.scanner import rotation_job


def test_default_is_off_and_old_config_files_load_with_it(tmp_path):
    assert AppConfig().auto_retrain_after == 0
    (tmp_path / "config.json").write_text(json.dumps({"thumbnail_max_edge": 256, "backup_dir": ""}))  # an old file
    cfg = AppConfig.load(tmp_path)
    assert (cfg.auto_retrain_after, cfg.thumbnail_max_edge) == (0, 256)
    cfg.auto_retrain_after = 40
    cfg.save()
    assert AppConfig.load(tmp_path).auto_retrain_after == 40


def test_an_invalid_stored_value_falls_back_to_off(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"auto_retrain_after": 7}))
    assert AppConfig.load(tmp_path).auto_retrain_after == 0


@pytest.mark.parametrize("after, new_answers, expected", [
    (0, 500, False),   # off: never, however many answers are waiting
    (20, 19, False), (20, 20, True),
    (40, 39, False), (40, 40, True),
    (60, 59, False), (60, 60, True),
])
def test_answers_trigger_retraining_only_as_chosen(monkeypatch, after, new_answers, expected):
    started = []
    monkeypatch.setattr(training, "retrain", lambda *a, **k: started.append(a[3]))
    config = AppConfig(auto_retrain_after=after)
    status = {"new_answers": new_answers, "job": {"state": "IDLE"}}
    assert training.retrain_if_due(config, None, [], "rotation", status) is expected
    assert started == (["rotation"] if expected else [])


def test_no_retraining_while_one_is_running(monkeypatch):
    monkeypatch.setattr(training, "retrain", lambda *a, **k: pytest.fail("started"))
    status = {"new_answers": 99, "job": {"state": "RUNNING"}}
    assert not training.retrain_if_due(AppConfig(auto_retrain_after=20), None, [], "blur", status)


def test_rotation_check_counts_decisions_only_when_automatic_is_on():
    meta = {"decisions": 0, "photos": 100}
    assert not rotation_job._should_retrain(meta, True, 100, 500, False, 0)
    assert not rotation_job._should_retrain(meta, True, 100, 39, False, 40)
    assert rotation_job._should_retrain(meta, True, 100, 40, False, 40)
    assert rotation_job._should_retrain(meta, True, 100, 0, True, 0)  # forced ("Retrain now")


def test_settings_and_manual_retrain_endpoints(app_config, monkeypatch):
    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", app_config.app_support_dir)
    calls = []
    monkeypatch.setattr(training, "retrain", lambda config, session, scope, model, forced=True: calls.append((model, forced)))
    from app.main import create_app

    with TestClient(create_app()) as client:
        assert client.get("/api/training/settings").json() == {"auto_retrain_after": 0, "choices": [0, 20, 40, 60]}
        assert client.post("/api/training/settings", json={"after": 20}).json()["auto_retrain_after"] == 20
        assert client.post("/api/training/settings", json={"after": 25}).status_code == 400
        assert AppConfig.load(app_config.app_support_path).auto_retrain_after == 20  # persisted
        assert client.post("/api/training/settings", json={"after": 0}).json()["auto_retrain_after"] == 0

        assert client.post("/api/training/blur/retrain").status_code == 200
        assert calls == [("blur", True)]  # the button retrains, whatever the setting
