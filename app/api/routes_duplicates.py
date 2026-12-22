from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.config import AppConfig
from app.deps import get_config, get_session
from app.scanner.duplicate_detection import detect_duplicates
from app.volumes import connected_sources

router = APIRouter(prefix="/api/duplicates", tags=["duplicates"])


@router.post("/detect")
def detect(session: Session = Depends(get_session), config: AppConfig = Depends(get_config)):
    """Manual on-demand recompute. Duplicate detection also runs automatically at
    the end of every scan; this exists for refreshing results without a rescan
    (e.g. after bulk-editing labels doesn't change anything here, but after
    photos were removed/added by other means)."""
    summary = detect_duplicates(
        session, config.duplicate_hamming_threshold, scope_roots=connected_sources(config.source_directories),
        bw_hamming_threshold=config.bw_duplicate_hamming_threshold,
    )
    session.flush()
    return asdict(summary)
