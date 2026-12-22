"""Combines technical metrics + configurable thresholds into an automated
quality label and reason list.

Resolution is deliberately excluded from the overall score: an old, low-resolution
family photo must not be penalized for its age (spec section 9/27). It is only
surfaced as an informational LOW_RESOLUTION reason.

This module never reads or writes manual_labels; a manual override always wins
and is applied by the caller (app/scanner/pipeline.py) after this returns.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import QualityThresholds
from app.scanner.quality_technical import TechnicalMetrics


@dataclass
class AutomatedLabelResult:
    blur_score: float
    exposure_score: float
    contrast_score: float
    resolution_score: float
    overall_quality_score: float
    quality_label: str
    reasons: list[str]


def _scale(value: float, poor: float, good: float) -> float:
    """Linear 0-100 scale; `poor` maps to 0 and `good` maps to 100 (direction-agnostic)."""
    if good == poor:
        return 100.0
    frac = (value - poor) / (good - poor)
    return max(0.0, min(100.0, frac * 100.0))


def blur_score_for(metrics: TechnicalMetrics, t: QualityThresholds, blur_check: str = "texture",
                   blur_probability: float | None = None) -> float:
    """0 (blurry) .. 100 (sharp). "texture": the original whole-frame check. "learned":
    the trained check's P(blurry); until it has seen the photo (e.g. right after a
    scan), the sharpness measure; a photo with too little detail to tell isn't blurry."""
    if blur_check == "learned":
        if blur_probability is not None:
            return (1.0 - blur_probability) * 100.0
        if metrics.sharpness is not None:
            return _scale(metrics.sharpness, t.sharpness_poor, t.sharpness_good)
        return 100.0
    return _scale(metrics.blur_laplacian_variance, t.blur_variance_poor, t.blur_variance_good)


def label_from_metrics(metrics: TechnicalMetrics, t: QualityThresholds, blur_check: str = "texture",
                       blur_probability: float | None = None) -> AutomatedLabelResult:
    blur_score = blur_score_for(metrics, t, blur_check, blur_probability)

    dark_component = _scale(metrics.dark_clip_pct, t.dark_clip_poor, t.dark_clip_good)
    bright_component = _scale(metrics.bright_clip_pct, t.bright_clip_poor, t.bright_clip_good)
    exposure_score = (dark_component + bright_component) / 2.0

    contrast_score = _scale(metrics.contrast_stddev, t.contrast_stddev_poor, t.contrast_stddev_good)

    long_edge = max(metrics.width, metrics.height)
    resolution_score = _scale(long_edge, t.min_long_edge_flag * 0.5, t.min_long_edge_flag * 2)

    overall = (
        t.weight_blur * blur_score
        + t.weight_exposure * exposure_score
        + t.weight_contrast * contrast_score
    )

    if overall >= t.overall_excellent_min:
        label = "EXCELLENT"
    elif overall >= t.overall_good_min:
        label = "GOOD"
    elif overall >= t.overall_review_min:
        label = "REVIEW"
    elif overall >= t.overall_poor_min:
        label = "POOR"
    else:
        label = "UNUSABLE"

    reasons: list[str] = []
    if blur_score < t.component_flag_max:
        reasons.append("BLUR")
    if dark_component < t.component_flag_max:
        reasons.append("UNDEREXPOSED")
    if bright_component < t.component_flag_max:
        reasons.append("OVEREXPOSED")
    if contrast_score < t.component_flag_max:
        reasons.append("LOW_CONTRAST")
    if long_edge < t.min_long_edge_flag:
        reasons.append("LOW_RESOLUTION")

    return AutomatedLabelResult(
        blur_score=blur_score,
        exposure_score=exposure_score,
        contrast_score=contrast_score,
        resolution_score=resolution_score,
        overall_quality_score=overall,
        quality_label=label,
        reasons=reasons,
    )


def corrupt_result() -> AutomatedLabelResult:
    return AutomatedLabelResult(
        blur_score=0.0,
        exposure_score=0.0,
        contrast_score=0.0,
        resolution_score=0.0,
        overall_quality_score=0.0,
        quality_label="UNUSABLE",
        reasons=["CORRUPT"],
    )
