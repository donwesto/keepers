from __future__ import annotations

from app.db.session import get_engine, init_engine
from app.logging_setup import app_logger, destructive_logger, setup_logging


def test_setup_logging_twice_writes_each_line_once(tmp_path):
    setup_logging(tmp_path)
    setup_logging(tmp_path)
    app_logger.info("only once, please")
    for h in app_logger.handlers:
        h.flush()
    assert (tmp_path / "app.log").read_text().count("only once, please") == 1
    assert len(app_logger.handlers) == 2 and len(destructive_logger.handlers) == 3


def test_database_waits_for_a_busy_writer(tmp_path):
    init_engine(tmp_path / "db.sqlite")
    with get_engine().connect() as conn:
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() >= 30000


def test_health_answers_and_pages_load_the_shared_script(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("KEEPERS_APP_SUPPORT_DIR", str(tmp_path / "app_support"))
    from app.main import app

    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"ok": True}
        for page in ("/", "/event", "/training", "/peoplelapse"):
            assert "/static/js/common.js" in client.get(page).text
