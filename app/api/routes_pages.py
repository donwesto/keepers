from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app import model_switches

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))
_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def asset_url(path: str) -> str:
    """/static URL that changes whenever the file does, so a browser never runs a stale
    app.js against a newer page (it caches /static files with no version otherwise)."""
    try:
        version = int((_STATIC_DIR / path).stat().st_mtime)
    except OSError:
        return f"/static/{path}"
    return f"/static/{path}?v={version}"


templates.env.globals["asset_url"] = asset_url


def models_off_class(request: Request) -> str:
    """Classes for <body> naming the models turned off (Tools → Models): the CSS hides
    what belongs to them (elements with data-model) from the first paint."""
    config = getattr(request.app.state, "config", None)
    return " ".join(f"model-off-{key}" for key in model_switches.off_keys(config)) if config is not None else ""


templates.env.globals["models_off_class"] = models_off_class


@router.get("/api/health")
def health():
    """Answered as long as the server runs; pages use it to notice a lost connection."""
    return {"ok": True}


@router.get("/")
def index(request: Request):
    config = getattr(request.app.state, "config", None)
    if config is not None and not config.setup_done:  # a first start: the setup screen comes first
        return RedirectResponse("/setup", status_code=303)
    return templates.TemplateResponse(request, "index.html", {})


@router.get("/training")
def training_page(request: Request):
    return templates.TemplateResponse(request, "training.html", {})


@router.get("/event")
def event_page(request: Request):
    return templates.TemplateResponse(request, "event.html", {})


@router.get("/peoplelapse")
def peoplelapse_page(request: Request):
    return templates.TemplateResponse(request, "peoplelapse.html", {})
