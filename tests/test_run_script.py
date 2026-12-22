"""Which window scripts/run.py opens: the installed Chrome app for its port, else the browser."""

from __future__ import annotations

import plistlib
from pathlib import Path

from scripts import run


def _app(folder: Path, name: str, url: str) -> Path:
    contents = folder / "Chrome Apps.localized" / f"{name}.app" / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CrAppModeShortcutURL": url}))
    return contents.parent


def test_the_installed_app_for_this_port_is_found(tmp_path: Path):
    _app(tmp_path, "Mail", "https://mail.example.com:8000/")
    app = _app(tmp_path, "Keepers", "http://127.0.0.1:8000/?x=1")
    assert run.installed_app("http://127.0.0.1:8000", tmp_path) == app
    assert run.installed_app("http://127.0.0.1:8001", tmp_path) is None  # the demo library


def test_without_an_installed_app_the_browser_opens(tmp_path: Path, monkeypatch):
    opened = []
    monkeypatch.setattr(run.webbrowser, "open", opened.append)
    monkeypatch.setattr(run, "installed_app", lambda url: None)
    run.open_keepers("http://127.0.0.1:8000")
    assert opened == ["http://127.0.0.1:8000"]
