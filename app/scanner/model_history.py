"""Every trained version of a model, so the training center can show how a model got
better or worse and go back to an earlier one.

One JSON list per model next to its weights (models/<name>_history.json), appended to
whenever a job saves a new version; the weights of each version are already kept as
<name>_v<N>.npz by the jobs.
"""

from __future__ import annotations

import json
from pathlib import Path


def history_path(models_dir: Path, name: str) -> Path:
    return models_dir / f"{name}_history.json"


def read(models_dir: Path, name: str) -> list[dict]:
    try:
        entries = json.loads(history_path(models_dir, name).read_text())
        return entries if isinstance(entries, list) else []
    except (FileNotFoundError, ValueError):
        return []


def record(models_dir: Path, name: str, meta: dict) -> None:
    entries = [e for e in read(models_dir, name) if e.get("version") != meta.get("version")]
    entries.append(dict(meta))
    history_path(models_dir, name).write_text(json.dumps(entries, indent=2))
