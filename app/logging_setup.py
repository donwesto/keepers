from __future__ import annotations

import logging
from pathlib import Path

# Two named loggers: general application events, and a distinct channel for anything
# that could mutate/delete a source file, so destructive operations are never buried
# in ordinary informational logging (spec section 25).
app_logger = logging.getLogger("keepers.app")
destructive_logger = logging.getLogger("keepers.destructive")


def setup_logging(logs_dir: Path) -> None:
    """Idempotent: calling it again (a second app start in the same process, tests)
    replaces the handlers instead of adding more, so lines are never written twice."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    for logger in (app_logger, destructive_logger):
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    app_handler = logging.FileHandler(logs_dir / "app.log", encoding="utf-8")
    app_handler.setFormatter(fmt)
    destructive_handler = logging.FileHandler(logs_dir / "destructive.log", encoding="utf-8")
    destructive_handler.setFormatter(fmt)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)

    app_logger.setLevel(logging.INFO)
    app_logger.addHandler(app_handler)
    app_logger.addHandler(console_handler)

    destructive_logger.setLevel(logging.INFO)
    destructive_logger.addHandler(destructive_handler)
    destructive_logger.addHandler(app_handler)
    destructive_logger.addHandler(console_handler)
