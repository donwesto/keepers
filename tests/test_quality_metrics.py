from __future__ import annotations

from pathlib import Path

from app.config import QualityThresholds
from app.scanner.image_io import open_image_readonly
from app.scanner.labeling import label_from_metrics
from app.scanner.quality_technical import compute_technical_metrics


def _metrics_for(path: Path):
    image = open_image_readonly(str(path))
    return compute_technical_metrics(image)


def test_blurred_image_has_lower_variance_than_sharp(source_dir: Path):
    sharp = _metrics_for(source_dir / "sharp.jpg")
    blurred = _metrics_for(source_dir / "blurred.jpg")
    assert blurred.blur_laplacian_variance < sharp.blur_laplacian_variance


def test_dark_image_flagged_underexposed(source_dir: Path):
    dark = _metrics_for(source_dir / "dark.jpg")
    result = label_from_metrics(dark, QualityThresholds())
    assert "UNDEREXPOSED" in result.reasons
    assert dark.dark_clip_pct > 0.7


def test_bright_image_flagged_overexposed(source_dir: Path):
    bright = _metrics_for(source_dir / "bright.jpg")
    result = label_from_metrics(bright, QualityThresholds())
    assert "OVEREXPOSED" in result.reasons
    assert bright.bright_clip_pct > 0.7


def test_flat_image_flagged_low_contrast(source_dir: Path):
    flat = _metrics_for(source_dir / "flat.jpg")
    result = label_from_metrics(flat, QualityThresholds())
    assert "LOW_CONTRAST" in result.reasons
    assert flat.contrast_stddev < QualityThresholds().contrast_stddev_poor


def test_blurred_image_flagged_blur(source_dir: Path):
    blurred = _metrics_for(source_dir / "blurred.jpg")
    result = label_from_metrics(blurred, QualityThresholds())
    assert "BLUR" in result.reasons


def test_sharp_well_exposed_image_scores_better_than_dark_image(source_dir: Path):
    sharp = _metrics_for(source_dir / "normal.jpg")
    dark = _metrics_for(source_dir / "dark.jpg")
    thresholds = QualityThresholds()
    sharp_result = label_from_metrics(sharp, thresholds)
    dark_result = label_from_metrics(dark, thresholds)
    assert sharp_result.overall_quality_score > dark_result.overall_quality_score


def test_low_resolution_does_not_by_itself_crater_the_overall_score():
    """An old, small-but-otherwise-clean scan must not be scored like a ruined photo
    just for being low-resolution (spec section 9/27)."""
    from app.scanner.quality_technical import TechnicalMetrics

    small_but_clean = TechnicalMetrics(
        width=200,
        height=150,
        blur_laplacian_variance=250.0,
        dark_clip_pct=0.01,
        bright_clip_pct=0.01,
        mean_brightness=120.0,
        contrast_stddev=50.0,
    )
    result = label_from_metrics(small_but_clean, QualityThresholds())
    assert result.quality_label in ("EXCELLENT", "GOOD")
    assert "LOW_RESOLUTION" in result.reasons  # still flagged informationally
