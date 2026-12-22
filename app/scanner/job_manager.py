"""Background scan orchestration.

Runs on a background thread (not the FastAPI event loop) so the browser UI stays
responsive while a scan is in progress. The expensive per-file analysis runs in a
pool of worker *processes* (not threads -- image decoding, hashing and face
detection are largely Python/GIL-bound, so threads barely use more than one core).
At most a couple of files per worker are in flight at once, so the app never has an
unbounded number of decoded images in memory (spec section 22, 16GB RAM target).
All database writes stay on the scan thread, so SQLite only ever has one writer.

Only one scan job runs at a time -- this matches the target hardware (one external
USB HDD) and keeps progress bookkeeping simple. Progress is persisted to the
`scan_jobs` table every fraction of a second, so status (and pause/resume)
survives an app restart.
"""

from __future__ import annotations

import datetime
import logging
from collections import deque
import multiprocessing
import os
import threading
import time
from concurrent.futures import ALL_COMPLETED, FIRST_COMPLETED, Future, ProcessPoolExecutor, wait

from app import content_models, face_models, model_switches, rotation_model
from app.config import AppConfig
from app.db.models import ScanJob
from app.db.session import session_scope
from app.scanner import blur_job
from app.scanner.discovery import DiscoveredFile, discover_images
from app.scanner.duplicate_detection import detect_duplicates
from app.scanner.content_job import content_controller
from app.scanner.face_job import face_controller
from app.scanner.labeling import corrupt_result
from app.scanner.moved import MovedPhotos
from app.scanner.pipeline import FileAnalysis, analyze_file, check_needs_processing, store_analysis
from app.scanner.reconcile import mark_missing_photos
from app.scanner.rotation_job import rotation_controller
from app.volumes import connected_sources

logger = logging.getLogger("keepers.app")

# Files queued per worker process: enough that a worker never sits idle waiting
# for the scan thread, few enough to bound memory (each one is a decoded image).
_IN_FLIGHT_PER_WORKER = 2
_PROGRESS_INTERVAL_SECONDS = 0.5


def _init_worker() -> None:
    # Each worker process gets one core's worth of work; stop OpenCV from also
    # spinning up its own thread pool per process and oversubscribing the CPU.
    import cv2

    cv2.setNumThreads(1)
    try:
        os.nice(5)  # keep the Mac (and the app's own UI) responsive during a long scan
    except OSError:
        pass


class ScanController:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pause_event = threading.Event()
        self._cancel_event = threading.Event()
        self._job_id: int | None = None
        self._running = False
        self._checks = True  # whether the job starts the checks when it's done
        # (time, files done) of the last ~30 s: the current speed, not the average since the start
        self._recent: deque[tuple[float, int]] = deque(maxlen=60)

    def is_running(self) -> bool:
        return self._running

    def start(self, config: AppConfig, root_path: str, checks: bool = True) -> int:
        """Scans root_path in the background. checks=False only catalogues: the photos
        go into the database, and rotation, blur, faces and content search are left
        for the event clean-up (or their own buttons)."""
        with self._lock:
            if self._running:
                raise RuntimeError("A scan is already running")
            self._pause_event.clear()
            self._cancel_event.clear()
            with session_scope() as session:
                job = ScanJob(root_path=root_path, status="RUNNING")
                session.add(job)
                session.flush()
                job_id = job.id
            self._job_id = job_id
            self._running = True
            self._checks = checks
            self._recent.clear()
            self._thread = threading.Thread(target=self._run, args=(config, root_path, job_id, checks), daemon=True)
            self._thread.start()
            return job_id

    def resume(self, config: AppConfig) -> int:
        """Resuming just re-runs a scan on the same root; already-analyzed,
        unchanged files are skipped automatically by process_file()."""
        with self._lock:
            if self._running:
                raise RuntimeError("A scan is already running")
            if self._job_id is None:
                raise RuntimeError("No previous scan to resume")
            with session_scope() as session:
                job = session.get(ScanJob, self._job_id)
                root_path = job.root_path if job else None
        if root_path is None:
            raise RuntimeError("No previous scan to resume")
        return self.start(config, root_path, checks=self._checks)

    def pause(self) -> None:
        self._pause_event.set()

    def cancel(self) -> None:
        self._cancel_event.set()

    def status(self) -> dict:
        if self._job_id is None:
            return {"status": "IDLE"}
        with session_scope() as session:
            job = session.get(ScanJob, self._job_id)
            if job is None:
                return {"status": "IDLE"}
            now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            elapsed = (now - job.started_at).total_seconds() if job.started_at else 0.0
            rate = job.total_processed / elapsed if elapsed > 0 else 0.0
            return {
                "job_id": job.id,
                "root_path": job.root_path,
                "status": job.status,
                "total_discovered": job.total_discovered,
                "total_processed": job.total_processed,
                "total_errors": job.total_errors,
                "current_file": job.current_file,
                "started_at": job.started_at.isoformat() if job.started_at else None,
                "updated_at": job.updated_at.isoformat() if job.updated_at else None,
                "error_message": job.error_message,
                "images_per_second": round(rate, 2),
                "remaining": max(0, job.total_discovered - job.total_processed),
                "checks": self._checks,  # False: catalogue only
                "recent_per_second": self._recent_rate(),
            }

    def _recent_rate(self) -> float | None:
        """Files per second over the last ~30 s while scanning (None before there's enough)."""
        if not self._running or len(self._recent) < 2:
            return None
        (t0, n0), (t1, n1) = self._recent[0], self._recent[-1]
        return round((n1 - n0) / (t1 - t0), 1) if t1 > t0 else None

    def _run(self, config: AppConfig, root_path: str, job_id: int, checks: bool = True) -> None:
        workers = config.effective_worker_count()
        max_in_flight = workers * _IN_FLIGHT_PER_WORKER
        progress = _Progress()
        in_flight: dict[Future, DiscoveredFile] = {}
        seen_paths: set[str] = set()
        # "spawn", not fork: forking a process that already has threads (uvicorn,
        # this scan thread) and macOS system frameworks loaded is unsafe.
        executor = ProcessPoolExecutor(
            max_workers=workers, mp_context=multiprocessing.get_context("spawn"), initializer=_init_worker
        )
        # With face search set up, it counts the faces; the quick count would be redone.
        count_faces_too = not (model_switches.enabled(config, "faces") and face_models.is_ready(config))
        moved = MovedPhotos()
        logger.info("Scan job %s: analyzing with %d worker processes", job_id, workers)
        try:
            for discovered in discover_images(root_path):
                if self._cancel_event.is_set():
                    break
                progress.discovered += 1
                progress.current_file = discovered.filename
                seen_paths.add(discovered.path)

                with session_scope() as session:
                    needed = check_needs_processing(session, discovered, moved)
                if needed:
                    in_flight[executor.submit(analyze_file, config, discovered.path, count_faces_too)] = discovered
                else:
                    progress.processed += 1  # unchanged since last scan: skipped, but counts as done

                if len(in_flight) >= max_in_flight:
                    self._collect(in_flight, progress, wait_for_all=False)
                self._report_progress(job_id, progress)

                if self._pause_event.is_set():
                    self._collect(in_flight, progress, wait_for_all=True)
                    self._report_progress(job_id, progress, force=True)
                    self._wait_if_paused(job_id)

            if self._cancel_event.is_set():
                for future in in_flight:
                    future.cancel()  # not-yet-started files; ones already running are still saved below
            self._collect(in_flight, progress, wait_for_all=True)
            self._report_progress(job_id, progress, force=True)

            missing = 0
            if not self._cancel_event.is_set():
                self._update_job(job_id, current_file="Checking for removed files…")
                with session_scope() as session:
                    missing = mark_missing_photos(session, root_path, seen_paths)

            if progress.processed > 0 or missing > 0:
                self._update_job(job_id, current_file="Detecting duplicates…")
                self._run_duplicate_detection(config)
                if checks:
                    self._start_rotation_check(config)
                    self._start_blur_check(config)
                    self._start_face_search(config, root_path)
                    self._start_content_indexing(config)

            final_status = "CANCELLED" if self._cancel_event.is_set() else "COMPLETED"
            self._update_job(job_id, status=final_status, current_file=None)
        except Exception as exc:  # noqa: BLE001 - scan loop must not crash the app
            logger.exception("Scan job %s failed", job_id)
            self._update_job(job_id, status="ERROR", error_message=str(exc)[:2000])
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
            self._running = False

    @staticmethod
    def _collect(in_flight: dict[Future, DiscoveredFile], progress: "_Progress", wait_for_all: bool) -> None:
        """Waits for at least one (or every) in-flight file, then saves the finished
        results to the DB in one transaction."""
        if not in_flight:
            return
        done, _ = wait(in_flight, return_when=ALL_COMPLETED if wait_for_all else FIRST_COMPLETED)
        with session_scope() as session:
            for future in done:
                discovered = in_flight.pop(future)
                if future.cancelled():
                    continue
                try:
                    analysis = future.result()
                except Exception as exc:  # noqa: BLE001 - e.g. a worker process crashed on this file
                    logger.warning("Unexpected failure processing %s: %s", discovered.path, exc)
                    analysis = FileAnalysis(result=corrupt_result(), error=f"Worker failed: {exc}"[:2000])
                outcome = store_analysis(session, discovered, analysis)
                progress.processed += 1
                if outcome == "error":
                    progress.errors += 1

    def _report_progress(self, job_id: int, progress: "_Progress", force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - progress.last_reported < _PROGRESS_INTERVAL_SECONDS:
            return
        progress.last_reported = now
        self._recent.append((now, progress.processed))
        self._update_job(
            job_id,
            total_processed=progress.processed,
            total_errors=progress.errors,
            total_discovered=progress.discovered,
            current_file=progress.current_file,
        )

    @staticmethod
    def _start_rotation_check(config: AppConfig) -> None:
        """Check new photos' orientation in the background once the scan is done --
        only if the model is installed (it's never downloaded without being asked)."""
        try:
            if (model_switches.enabled(config, "rotation") and rotation_model.is_ready(config)
                    and not rotation_controller.is_running()):
                rotation_controller.start(config, connected_sources(config.source_directories))
        except Exception:  # noqa: BLE001 - a rotation check must never fail the scan job
            logger.exception("Couldn't start the rotation check after the scan")

    @staticmethod
    def _start_blur_check(config: AppConfig) -> None:
        """Measure and check new photos with the learned blur check once it has been
        trained (it waits for the rotation check, whose image features it shares)."""
        try:
            if (model_switches.enabled(config, "blur") and blur_job.is_trained(config) and rotation_model.is_ready(config)
                    and not blur_job.blur_controller.is_running()):
                blur_job.blur_controller.start(config, connected_sources(config.source_directories))
        except Exception:  # noqa: BLE001 - a blur check must never fail the scan job
            logger.exception("Couldn't start the blur check after the scan")

    @staticmethod
    def _start_face_search(config: AppConfig, root_path: str) -> None:
        """Once face search has been set up: find the faces in the scanned folder's photos
        it hasn't looked at yet -- new ones, and those of a folder brought back into the
        library (unchanged files, so the scan skipped them). Waits for the other checks."""
        try:
            if model_switches.enabled(config, "faces") and face_models.is_ready(config) and not face_controller.is_running():
                face_controller.start(config, connected_sources(config.source_directories), folder=root_path)
        except Exception:  # noqa: BLE001 - face search must never fail the scan job
            logger.exception("Couldn't start face search after the scan")

    @staticmethod
    def _start_content_indexing(config: AppConfig) -> None:
        """Describe new photos for content search once it has been set up (it waits for
        the other checks)."""
        try:
            if (model_switches.enabled(config, "content") and content_models.is_ready(config)
                    and not content_controller.is_running()):
                content_controller.start(config, connected_sources(config.source_directories))
        except Exception:  # noqa: BLE001 - content search must never fail the scan job
            logger.exception("Couldn't start content search indexing after the scan")

    @staticmethod
    def _run_duplicate_detection(config: AppConfig) -> None:
        try:
            with session_scope() as session:
                summary = detect_duplicates(
                    session, config.duplicate_hamming_threshold,
                    scope_roots=connected_sources(config.source_directories),
                    bw_hamming_threshold=config.bw_duplicate_hamming_threshold,
                )
            logger.info(
                "Duplicate detection: %d exact-duplicate photos in %d groups, "
                "%d possible-visual-duplicate photos in %d groups, %d B&W/colour photos in %d groups",
                summary.exact_duplicate_photos,
                summary.exact_duplicate_groups,
                summary.visual_duplicate_photos,
                summary.visual_duplicate_groups,
                summary.bw_duplicate_photos,
                summary.bw_duplicate_groups,
            )
        except Exception:  # noqa: BLE001 - duplicate detection must never fail the scan job
            logger.exception("Duplicate detection failed; scan results are otherwise unaffected")

    def _wait_if_paused(self, job_id: int) -> None:
        if self._pause_event.is_set():
            self._update_job(job_id, status="PAUSED")
            while self._pause_event.is_set() and not self._cancel_event.is_set():
                time.sleep(0.5)
            if not self._cancel_event.is_set():
                self._update_job(job_id, status="RUNNING")

    @staticmethod
    def _update_job(job_id: int, **fields) -> None:
        with session_scope() as session:
            job = session.get(ScanJob, job_id)
            if job is None:
                return
            for key, value in fields.items():
                setattr(job, key, value)


class _Progress:
    def __init__(self) -> None:
        self.discovered = 0
        self.processed = 0  # analyzed + errors + skipped-as-unchanged
        self.errors = 0
        self.current_file: str | None = None
        self.last_reported = 0.0


scan_controller = ScanController()
