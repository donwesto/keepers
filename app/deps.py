from __future__ import annotations

from collections.abc import Iterator

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app import model_switches
from app.config import AppConfig
from app.db.session import session_scope


def get_config(request: Request) -> AppConfig:
    return request.app.state.config


def get_session() -> Iterator[Session]:
    with session_scope() as session:
        yield session


def require_model(config: AppConfig, key: str) -> None:
    """409 when the user turned this model off (Tools → Models)."""
    if not model_switches.enabled(config, key):
        raise HTTPException(409, str(model_switches.ModelOff(key)))
