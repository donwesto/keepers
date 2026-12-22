"""Tools → Models: which of the app's models may run for this data folder
(app/model_switches.py)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app import model_switches
from app.config import AppConfig
from app.deps import get_config

router = APIRouter(prefix="/api/models", tags=["models"])


class SwitchesRequest(BaseModel):
    switches: dict[str, bool]  # model key -> on


def _answer(config: AppConfig) -> dict:
    return {"models": model_switches.listing(config), "off": model_switches.off_keys(config)}


@router.get("")
def list_models(config: AppConfig = Depends(get_config)):
    return _answer(config)


@router.post("")
def set_models(body: SwitchesRequest, config: AppConfig = Depends(get_config)):
    """Turns models on or off; saved in this data folder's config.json. A check of a model
    turned off that is running now finishes; none starts after it."""
    try:
        model_switches.set_switches(config, body.switches)
    except KeyError as exc:
        raise HTTPException(400, f"Unknown model {exc.args[0]!r}") from exc
    return _answer(config)
