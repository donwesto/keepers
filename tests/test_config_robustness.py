"""A damaged or foreign config.json must never keep the app from starting."""

from __future__ import annotations

import json

from app.config import AppConfig


def test_damaged_config_starts_with_defaults_and_keeps_the_file(tmp_path):
    (tmp_path / "config.json").write_text('{"source_directories": ["/Volumes/Ph')  # cut off mid-write
    cfg = AppConfig.load(tmp_path)
    assert cfg.source_directories == []
    damaged = list(tmp_path.glob("config_damaged_*.json"))
    assert len(damaged) == 1 and damaged[0].read_text().startswith('{"source_directories"')
    assert json.loads((tmp_path / "config.json").read_text())["source_directories"] == []


def test_unknown_settings_are_ignored(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({
        "source_directories": ["/Volumes/Photos"],
        "setting_from_a_newer_version": 1,
        "quality_thresholds": {"blur_variance_poor": 12.0, "threshold_from_a_newer_version": 2},
    }))
    cfg = AppConfig.load(tmp_path)
    assert cfg.source_directories == ["/Volumes/Photos"]
    assert cfg.quality_thresholds.blur_variance_poor == 12.0


def test_save_leaves_no_temporary_file(tmp_path):
    cfg = AppConfig(app_support_dir=str(tmp_path), source_directories=["/a"])
    cfg.save()
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["config.json"]
    assert AppConfig.load(tmp_path).source_directories == ["/a"]
