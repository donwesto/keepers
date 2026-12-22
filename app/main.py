from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import routes_albums, routes_models, routes_blur, routes_content, routes_event, routes_peoplelapse, routes_training, routes_faces, routes_metadata, routes_rename, routes_duplicates, routes_folders, routes_library, routes_pages, routes_photos, routes_rotation, routes_scan, routes_setup, routes_storage, routes_video_still
from app import content_search, peoplelapse, storage, video_still
from app.config import DEFAULT_APP_SUPPORT_DIR, DB_FILENAME, get_config, home_dir, read_data_location
from app.legacy_name import OLD_HOME, migrate as migrate_legacy_name
from app.scanner.content_job import library_shas
from app.volumes import connected_sources
from app.db.session import init_engine
from app.logging_setup import app_logger, setup_logging


def open_data(app: FastAPI) -> bool:
    """Open the database where it lives now. False (and nothing is created) when it was
    moved to a folder that can't be reached, e.g. a drive that isn't connected: starting
    an empty database in its place would look like the whole library was lost."""
    moved_to = read_data_location(home_dir())
    if moved_to is not None and not (moved_to / DB_FILENAME).exists():
        app.state.config = None
        app.state.missing_data_dir = str(moved_to)
        return False
    config = get_config()
    config.ensure_dirs()
    setup_logging(config.logs_dir)
    init_engine(config.db_path)
    app.state.config = config
    app.state.missing_data_dir = None
    content_search.warm_up(config, lambda: library_shas(connected_sources(config.source_directories)))
    app_logger.info("Application started. App data dir: %s", config.app_support_dir)
    return True


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Data from the app's earlier name (Photo Quality) is taken over first. Only the
    # default folder is: a folder chosen with KEEPERS_APP_SUPPORT_DIR (the demo) never is.
    home = home_dir()
    migrate_legacy_name(home, OLD_HOME if home == DEFAULT_APP_SUPPORT_DIR else None)
    open_data(app)
    stop_backups = storage.start_auto_backup(lambda: app.state.config)
    yield
    stop_backups.set()
    peoplelapse.clear_temp()
    video_still.clear_temp()
    app_logger.info("Application shutting down.")


_GATE_PAGE = (Path(__file__).resolve().parent / "templates" / "storage_gate.html")
_GATE_OPEN = ("/static", "/api/storage", "/api/health")


async def storage_gate(request: Request, call_next):
    """While the database is being moved, or can't be reached, nothing else is answered:
    pages show a notice instead, API calls get a 503."""
    path = request.url.path
    if path.startswith(_GATE_OPEN):
        return await call_next(request)
    state = request.app.state
    missing = getattr(state, "missing_data_dir", None)
    if missing and open_data(request.app):  # the drive is back
        missing = None
    if not missing and not storage.is_moving():
        return await call_next(request)
    if path.startswith("/api/"):
        detail = "The database is being moved." if not missing else f"The database folder isn't connected: {missing}"
        return JSONResponse({"detail": detail}, status_code=503)
    return HTMLResponse(_GATE_PAGE.read_text(encoding="utf-8"), status_code=503)


def create_app() -> FastAPI:
    app = FastAPI(title="Keepers", lifespan=lifespan)
    app.middleware("http")(storage_gate)
    app.include_router(routes_storage.router)
    app.include_router(routes_pages.router)
    app.include_router(routes_setup.router)
    app.include_router(routes_photos.router)
    app.include_router(routes_scan.router)
    app.include_router(routes_duplicates.router)
    app.include_router(routes_library.router)
    app.include_router(routes_folders.router)
    app.include_router(routes_rotation.router)
    app.include_router(routes_blur.router)
    app.include_router(routes_faces.router)
    app.include_router(routes_content.router)
    app.include_router(routes_training.router)
    app.include_router(routes_event.router)
    app.include_router(routes_peoplelapse.router)
    app.include_router(routes_video_still.router)
    app.include_router(routes_rename.router)
    app.include_router(routes_metadata.router)
    app.include_router(routes_albums.router)
    app.include_router(routes_models.router)
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    return app


app = create_app()
