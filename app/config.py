"""Application configuration.

All persistent app data (database, thumbnails, logs, this config file) lives under
`app_support_dir`, which defaults to `~/Library/Application Support/Keepers`.
Nothing here ever points at a location inside a user's source photo directories.

Quality thresholds are stored in config.json (not hardcoded) so a future calibration
workflow (Phase 3) can adjust them per photo collection.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

DEFAULT_APP_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "Keepers"

# Camera RAW formats. Only read -- through the JPEG every camera embeds in them
# (app/scanner/image_io.py); they are never developed or written to.
RAW_EXTENSIONS = {
    ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".rw2", ".orf", ".raf",
    ".dng", ".pef", ".srw", ".x3f", ".3fr", ".iiq", ".erf", ".kdc", ".mrw", ".mef", ".mos",
}

SUPPORTED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".heic", ".heif",
} | RAW_EXTENSIONS

# Videos are listed in the library (a frame as thumbnail, the file played in the large
# view) and are the source of a "still from video" (app/video_still.py). None of the
# photo checks (quality, blur, rotation, faces, duplicates, content) look at them:
# they are stored with scan_status "VIDEO", and those checks only take "ANALYZED".
VIDEO_EXTENSIONS = {".mov", ".mp4"}
LIBRARY_EXTENSIONS = SUPPORTED_EXTENSIONS | VIDEO_EXTENSIONS


@dataclass
class QualityThresholds:
    blur_variance_poor: float = 40.0
    blur_variance_good: float = 200.0
    # The newer sharpness measure (0-1). Not used for labels yet: it is compared with
    # the old one on the user's sharp/blurry verdicts first. A photo would count as
    # blurry below the midpoint (score < component_flag_max).
    sharpness_poor: float = 0.35
    sharpness_good: float = 0.55
    dark_clip_poor: float = 0.50
    dark_clip_good: float = 0.05
    bright_clip_poor: float = 0.50
    bright_clip_good: float = 0.05
    contrast_stddev_poor: float = 10.0
    contrast_stddev_good: float = 45.0
    min_long_edge_flag: int = 400
    overall_excellent_min: float = 85.0
    overall_good_min: float = 65.0
    overall_review_min: float = 40.0
    overall_poor_min: float = 15.0
    component_flag_max: float = 50.0
    weight_blur: float = 0.5
    weight_exposure: float = 0.3
    weight_contrast: float = 0.2


AUTO_RETRAIN_CHOICES = (0, 20, 40, 60)


@dataclass
class AppConfig:
    app_support_dir: str = str(DEFAULT_APP_SUPPORT_DIR)
    source_directories: list[str] = field(default_factory=list)
    thumbnail_max_edge: int = 512
    # Longest edge of the large view shown when you click a thumbnail. Big enough
    # to look sharp full-screen on a Retina display, small enough to load fast.
    preview_max_edge: int = 3000
    # Worker processes used to analyze images during a scan. 0 = automatic (one per
    # CPU core, leaving one free for the app itself).
    worker_count: int = 0
    quality_thresholds: QualityThresholds = field(default_factory=QualityThresholds)
    # Max Hamming distance (out of 64 bits) between two perceptual hashes to treat
    # them as visually near-duplicate. 0 would mean "identical hash only"; a few
    # bits of slack catches re-compressed/resized copies of the same photo.
    duplicate_hamming_threshold: int = 6
    # Same, for a black-and-white version against a colour version of a photo. Their
    # hashes are compared colour-independently (see app/scanner/hashing.py), which is
    # a little noisier: on a real library true pairs were 0-8 bits apart, unrelated
    # photos 12 or more.
    bw_duplicate_hamming_threshold: int = 8
    # Rotation classifier: suggest turning a photo only when it is at least this sure.
    # Upside-down (180) needs more: real upside-down photos are rare, and dark or
    # textured scenes fool the model into it far more often than into 90/270.
    rotation_threshold: float = 0.9
    rotation_threshold_180: float = 0.99
    # Which blur check sets the BLUR reason and the blur part of the quality score:
    # "texture" (the original whole-frame check) or "learned" (trained on the user's
    # sharp/blurry verdicts, app/scanner/blur_job.py). Only the user switches it.
    blur_check: str = "texture"
    # The learned blur check also looks at full-resolution crops (the most detailed
    # area and the largest face) instead of only the thumbnail: more accurate, but the
    # first check reads every photo once more. Switched by the user.
    blur_detail_crops: bool = False
    # The bad-blur filter ("Bad blur" collection): photos the learned check rates at
    # least this likely badly blurred. Set in the training center, where its precision
    # at each threshold is shown.
    bad_blur_threshold: float = 0.8
    # Backup location: a second copy of the database and everything around it (e.g. on
    # an external drive), brought up to date from this one by app/storage.py. Empty = none.
    backup_dir: str = ""
    # Bring the backup up to date by itself, once a day while the app runs.
    backup_auto: bool = False
    # When the backup was last brought up to date (ISO time), for when its drive is away.
    backup_last_sync: str = ""
    # Automatic retraining in the training center: 0 = off (retrain with "Retrain now"),
    # otherwise retrain after this many new answers (see AUTO_RETRAIN_CHOICES).
    auto_retrain_after: int = 0
    # Models the user turned off for this data folder (Tools → Models): they are never
    # run and their features are hidden. Keys of app/model_switches.MODELS.
    disabled_models: list[str] = field(default_factory=list)
    # The first-run setup screen (/setup) was finished or skipped. False only for a data
    # folder the app has just created (see load()); configs written before the setup
    # screen existed lack the key and count as set up.
    setup_done: bool = True

    def effective_worker_count(self) -> int:
        if self.worker_count > 0:
            return self.worker_count
        return max(1, (os.cpu_count() or 2) - 1)

    @property
    def app_support_path(self) -> Path:
        return Path(self.app_support_dir)

    @property
    def db_path(self) -> Path:
        return self.app_support_path / "keepers.db"

    @property
    def thumbnails_dir(self) -> Path:
        return self.app_support_path / "thumbnails"

    @property
    def previews_dir(self) -> Path:
        """Only the old cache of large views from earlier versions, which no longer
        writes there (see storage.legacy_previews)."""
        return self.app_support_path / "previews"

    @property
    def models_dir(self) -> Path:
        """Downloaded/trained models (the rotation model and its retrained weights)."""
        return self.app_support_path / "models"

    @property
    def rotation_features_dir(self) -> Path:
        """Per-photo model features (one small file per content hash), computed once
        from the thumbnail so retraining and re-checking never redo the slow part."""
        return self.app_support_path / "rotation_features"

    @property
    def blur_crop_features_dir(self) -> Path:
        """Image-model features of each photo's detail crops (per content hash)."""
        return self.app_support_path / "blur_crop_features"

    @property
    def content_embeddings_dir(self) -> Path:
        """Each photo's vector for content search (per content hash, from its thumbnail)."""
        return self.app_support_path / "content_embeddings"

    @property
    def face_crops_dir(self) -> Path:
        """Small square pictures of every found face (per content hash and face number),
        for the People views, so they never have to decode a large preview."""
        return self.app_support_path / "face_crops"

    @property
    def logs_dir(self) -> Path:
        return self.app_support_path / "logs"

    @property
    def config_path(self) -> Path:
        return self.app_support_path / "config.json"

    @property
    def peoplelapse_dir(self) -> Path:
        """Videos earlier versions of PeopleLapse kept; videos are only made temporarily now."""
        return self.app_support_path / "peoplelapse"

    def ensure_dirs(self) -> None:
        self.app_support_path.mkdir(parents=True, exist_ok=True)
        self.thumbnails_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    def save(self) -> None:
        """Written to a temporary file first and then swapped in, so a crash or a full
        disk mid-write can never leave a half-written config.json behind."""
        self.ensure_dirs()
        data = asdict(self)
        tmp = self.config_path.with_name(f".{self.config_path.name}.tmp")
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.config_path)

    @classmethod
    def load(cls, app_support_dir: Path | None = None) -> "AppConfig":
        base = app_support_dir or DEFAULT_APP_SUPPORT_DIR
        path = base / "config.json"
        if not path.exists():
            # No config and no database: a first start, so the setup screen is shown.
            cfg = cls(app_support_dir=str(base), setup_done=(base / DB_FILENAME).exists())
            cfg.save()
            return cfg
        try:
            with open(path) as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("config.json does not hold an object")
        except ValueError as exc:  # unreadable JSON; an OSError (e.g. permissions) still fails loudly
            # A damaged config must not keep the app from starting: keep the file for
            # inspection and start from the defaults (the library folders are re-added).
            backup = path.with_name(f"config_damaged_{datetime.datetime.now():%Y%m%d_%H%M%S}.json")
            try:
                os.replace(path, backup)
            except OSError:
                backup = None
            logging.getLogger("keepers.app").error(
                "Could not read %s (%s); starting with default settings. Damaged file kept as %s", path, exc, backup)
            cfg = cls(app_support_dir=str(base))
            cfg.save()
            return cfg
        thresholds_raw = raw.pop("quality_thresholds", {}) or {}
        # Settings this version doesn't know (written by a newer or older version) are
        # ignored instead of failing the start.
        known = {f.name for f in fields(cls)} - {"app_support_dir", "quality_thresholds"}
        known_thresholds = {f.name for f in fields(QualityThresholds)}
        cfg = cls(**{k: v for k, v in raw.items() if k in known}, app_support_dir=str(base))
        cfg.quality_thresholds = QualityThresholds(
            **{k: v for k, v in thresholds_raw.items() if k in known_thresholds})
        if cfg.auto_retrain_after not in AUTO_RETRAIN_CHOICES:  # hand-edited or damaged value
            cfg.auto_retrain_after = 0
        if not isinstance(cfg.disabled_models, list):
            cfg.disabled_models = []
        cfg.disabled_models = [k for k in cfg.disabled_models if isinstance(k, str)]
        return cfg


# Where the app looks first. After the database was moved (app/storage.py), this folder
# holds only LOCATION_FILE, which says where the data lives now.
LOCATION_FILE = "location.json"
DB_FILENAME = "keepers.db"


def home_dir() -> Path:
    """The default data folder, or the one KEEPERS_APP_SUPPORT_DIR names."""
    override = os.environ.get("KEEPERS_APP_SUPPORT_DIR")
    return Path(override) if override else DEFAULT_APP_SUPPORT_DIR


def read_data_location(home: Path) -> Path | None:
    """The folder the database was moved to, or None while it is in `home` itself."""
    try:
        with open(home / LOCATION_FILE) as f:
            target = json.load(f).get("data_dir")
    except (OSError, ValueError, AttributeError):
        return None
    return Path(target) if isinstance(target, str) and target else None


def write_data_location(home: Path, target: Path | None) -> None:
    """Remember where the data lives (None: back in `home`). Swapped in atomically."""
    pointer = home / LOCATION_FILE
    back_home = target is None or Path(target) == home
    if back_home and not pointer.exists():
        return
    home.mkdir(parents=True, exist_ok=True)
    tmp = pointer.with_name(f".{pointer.name}.tmp")
    with open(tmp, "w") as f:
        json.dump({"data_dir": None if back_home else str(target)}, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, pointer)


def data_dir() -> Path:
    """Where the database and everything around it lives right now."""
    home = home_dir()
    return read_data_location(home) or home


def get_config() -> AppConfig:
    """Load the config from the data folder (see home_dir() and read_data_location())."""
    return AppConfig.load(data_dir())
