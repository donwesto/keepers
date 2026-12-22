#!/usr/bin/env python3
"""Stops personal data from reaching git: run by the hooks in scripts/git-hooks.

Checks what is about to be committed or pushed for
  - files that should never be in the repository: databases, models and weights,
    photos and videos, sidecars and data exports, anything larger than 2 MB;
  - photo-style file names (camera numbering) in text;
  - your own private patterns (names, paths, old email addresses), one regular
    expression per line in .git/info/private-patterns. That file lives inside .git,
    so it is never committed or pushed itself.

Usage (the hooks do this):
  privacy_check.py staged              changes staged for the next commit
  privacy_check.py message <file>      a commit message
  privacy_check.py range <revs>...     commits about to be pushed (and their authors)
  privacy_check.py history             every commit on every local branch

Exit code 1 lists what was found. In a real exception: git commit / git push --no-verify.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024

BLOCKED_EXTENSIONS = {
    # databases and app data
    ".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".db-journal",
    # models, weights, features, embeddings
    ".onnx", ".pt", ".pth", ".ckpt", ".safetensors", ".bin", ".h5", ".tflite",
    ".pkl", ".joblib", ".npz", ".npy",
    # metadata sidecars and data exports
    ".xmp", ".csv", ".tsv", ".log",
    # photos and videos
    ".jpg", ".jpeg", ".png", ".gif", ".heic", ".heif", ".tif", ".tiff", ".webp",
    ".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".rw2",
    ".orf", ".raf", ".pef", ".srw", ".x3f", ".mp4", ".mov", ".m4v", ".avi",
}
# App icons and README screenshots may be images, but only inside these folders.
ALLOWED_MEDIA_DIRS = ("app/static/", "docs/screenshots/")
MEDIA_EXTENSIONS = {".png", ".gif", ".jpg", ".jpeg", ".webp"}

# Camera file numbering, like IMG_1234, DSC01234 or P1234567 (Olympus/Panasonic).
PHOTO_NAME = re.compile(r"\b(?:IMG|DSC[NF]?|PXL|MVI|VID|GOPR|DJI)_?\d{4,}|\bP\d{7}\b", re.IGNORECASE)
# Obviously made-up names, fine as examples in docs and tests.
EXAMPLE_NAMES = {"img_1234", "dsc01234", "p1234567"}


def git(*args: str, input: str | None = None) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, errors="replace", check=True, input=input).stdout


def private_patterns() -> list[re.Pattern]:
    path = Path(git("rev-parse", "--git-path", "info/private-patterns").strip())
    if not path.exists():
        return []
    patterns = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            patterns.append(re.compile(line, re.IGNORECASE))
    return patterns


class Findings:
    def __init__(self) -> None:
        self.items: list[str] = []
        self.patterns = private_patterns()

    def text(self, where: str, text: str) -> None:
        for number, line in enumerate(text.splitlines(), 1):
            for pattern in [PHOTO_NAME, *self.patterns]:
                match = next((m for m in pattern.finditer(line) if m.group(0).lower() not in EXAMPLE_NAMES), None)
                if match:
                    self.items.append(f"{where}:{number}: personal detail? “{match.group(0)}”  in: {line.strip()[:100]}")
                    break

    def file(self, where: str, path: str, size: int) -> None:
        ext = os.path.splitext(path)[1].lower()
        if ext in BLOCKED_EXTENSIONS and not (ext in MEDIA_EXTENSIONS and path.startswith(ALLOWED_MEDIA_DIRS)):
            self.items.append(f"{where}: {path}: file type {ext} must not be in the repository")
        elif size > MAX_BYTES:
            self.items.append(f"{where}: {path}: {size / 1e6:.1f} MB, larger than 2 MB")
        self.text(f"{where}: file name", path)

    def report(self, what: str) -> int:
        if not self.items:
            return 0
        print(f"\n✋ Privacy check stopped the {what}:\n", file=sys.stderr)
        for item in self.items[:40]:
            print("  " + item, file=sys.stderr)
        if len(self.items) > 40:
            print(f"  … and {len(self.items) - 40} more", file=sys.stderr)
        print("\nRemove it, or if this really is fine, repeat with --no-verify.\n", file=sys.stderr)
        return 1


def added_lines(diff: str) -> dict[str, str]:
    """{path: added text} from a unified diff."""
    out: dict[str, list[str]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif path and line.startswith("+") and not line.startswith("+++"):
            out.setdefault(path, []).append(line[1:])
    return {p: "\n".join(lines) for p, lines in out.items()}


def check_staged() -> int:
    f = Findings()
    for line in git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0"):
        if line:
            size = int(git("cat-file", "-s", f":{line}").strip() or 0)
            f.file("staged", line, size)
    for path, text in added_lines(git("diff", "--cached", "-U0", "--no-color", "--text")).items():
        f.text(path, text)
    return f.report("commit")


def check_message(path: str) -> int:
    f = Findings()
    text = "\n".join(l for l in Path(path).read_text(encoding="utf-8").splitlines() if not l.startswith("#"))
    f.text("commit message", text)
    return f.report("commit")


def check_commits(revs: list[str], what: str) -> int:
    f = Findings()
    commits = git("rev-list", *revs).split()
    for sha in commits:
        short = sha[:7]
        meta = git("show", "-s", "--format=%an <%ae>%n%cn <%ce>%n%B", sha)
        f.text(f"commit {short} author/message", meta)
        for entry in git("diff-tree", "-r", "--root", "--no-commit-id", "--diff-filter=ACMR", "-z", "--name-only", sha).split("\0"):
            if entry:
                size = int(git("cat-file", "-s", f"{sha}:{entry}").strip() or 0)
                f.file(f"commit {short}", entry, size)
        for path, text in added_lines(git("show", "--format=", "-U0", "--no-color", "--text", "--root", sha)).items():
            f.text(f"commit {short} {path}", text)
    return f.report(what)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    mode = argv[0]
    if mode == "staged":
        return check_staged()
    if mode == "message":
        return check_message(argv[1])
    if mode == "range":
        return check_commits(argv[1:], "push")
    if mode == "history":
        return check_commits(["--branches"], "check")
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
