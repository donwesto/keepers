"""Show a photo in the macOS Finder (a new Finder window with the file selected).

Read-only: `open -R` only reveals the file, it never opens, moves or changes it.
"""

from __future__ import annotations

import subprocess
import sys


def reveal_in_finder(path: str) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("Showing files in the Finder only works on macOS")
    # Argument list, no shell: the path is passed through untouched, whatever it contains.
    subprocess.run(["open", "-R", path], check=True, timeout=10, capture_output=True)


_CHOOSE_FOLDER_SCRIPT = [
    "on run argv",
    "activate",  # bring the dialog in front of the browser
    "POSIX path of (choose folder with prompt (item 1 of argv) default location (POSIX file (item 2 of argv)))",
    "end run",
]


def choose_folder(prompt: str, start: str) -> str | None:
    """Show the standard macOS "Choose a folder" dialog; returns the chosen folder's
    path, or None if the user cancelled. Blocks until the dialog is closed."""
    if sys.platform != "darwin":
        raise RuntimeError("The Finder folder dialog only works on macOS")
    args = ["osascript"]
    for line in _CHOOSE_FOLDER_SCRIPT:
        args += ["-e", line]
    # prompt/start go in as arguments, never pasted into the script text.
    result = subprocess.run(args + [prompt, start], capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        if "-128" in result.stderr:  # "User canceled."
            return None
        raise RuntimeError(result.stderr.strip() or "The folder dialog failed")
    return result.stdout.strip().rstrip("/") or "/"
