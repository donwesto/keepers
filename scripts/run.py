"""Entrypoint: launches the app and opens it in the default browser.

Run with: python scripts/run.py           your own library (port 8000)
          python scripts/run.py --demo    a separate demo library (port 8001), e.g. for
                                          screenshots: its own data folder, so nothing
                                          of your own library shows or changes
"""

from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn

HOST = "127.0.0.1"
DEMO_DATA_DIR = Path.home() / "Library" / "Application Support" / "Keepers Demo"


def installed_app(url: str, applications: Path | None = None) -> Path | None:
    """Keepers installed as a Chrome app (⋮ → Install page as app) for this server's
    port, or None."""
    applications = applications or Path.home() / "Applications"
    for app in sorted(applications.glob("Chrome Apps*/*.app")):
        try:
            with open(app / "Contents" / "Info.plist", "rb") as f:
                installed = urlsplit(plistlib.load(f).get("CrAppModeShortcutURL", ""))
            if installed.hostname in ("127.0.0.1", "localhost") and installed.port == urlsplit(url).port:
                return app
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
    return None


def open_keepers(url: str) -> None:
    """The installed app if there is one (macOS), else the default browser."""
    app = installed_app(url) if sys.platform == "darwin" else None
    if app is None or subprocess.run(["open", str(app)], check=False).returncode != 0:
        webbrowser.open(url)


def _open_browser_when_ready(url: str) -> None:
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1)
            open_keepers(url)
            return
        except Exception:
            time.sleep(0.3)


def main() -> None:
    parser = argparse.ArgumentParser(description="Start Keepers and open it (the installed app, else the browser).")
    parser.add_argument("--demo", action="store_true",
                        help=f"use the demo library in {DEMO_DATA_DIR} instead of your own")
    parser.add_argument("--port", type=int, help="port to serve on (default 8000, with --demo 8001)")
    parser.add_argument("--open-only", action="store_true", help="open an already running Keepers, start nothing")
    args = parser.parse_args()
    if args.demo:
        # Read by app.config before the app starts. The demo folder is never taken for
        # the real one: the migration from the earlier name only looks at the default folder.
        os.environ["KEEPERS_APP_SUPPORT_DIR"] = str(DEMO_DATA_DIR)
    port = args.port or (8001 if args.demo else 8000)
    url = f"http://{HOST}:{port}"
    if args.open_only:
        open_keepers(url)
        return
    threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()
    uvicorn.run("app.main:app", host=HOST, port=port, reload=False, log_level="info")


if __name__ == "__main__":
    main()
