"""The /api/photos routes. They live in app/api/photos/, one module per feature; this
module puts their routers together into `router` (included by app/main.py) and keeps
the public names importable from here as before."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.photos import deletion, export, listing, media, review, rotation
from app.api.photos.common import (
    MANUAL_ASSIGNABLE_LABELS,
    MAX_BULK_PHOTOS,
    MAX_BULK_ROTATE,
    MIN_CONFIRM_DELAY_SECONDS,
    BulkIdsRequest,
)
from app.api.photos.deletion import (
    BulkDeleteConfirmBody,
    BulkDeleteRequestBody,
    ConfirmDeleteRequest,
    bulk_delete_confirm,
    bulk_delete_request,
    confirm_delete,
    request_delete,
)
from app.api.photos.listing import (
    bad_blur_clause,
    list_photos,
    photo_facets,
    photo_stats,
)
from app.api.photos.media import (
    get_focus_point,
    get_full_size,
    get_photo,
    get_preview,
    get_thumbnail,
    get_video,
    reveal_photo,
)
from app.api.photos.review import (
    BlurVerdictRequest,
    BulkBlurVerdictRequest,
    BulkDismissTagRequest,
    BulkQualityUpdateRequest,
    DismissTagRequest,
    MarkRequest,
    QualityUpdateRequest,
    RatingRequest,
    bulk_dismiss_tag,
    bulk_reset_quality,
    bulk_set_blur_verdict,
    bulk_unmark_delete,
    bulk_update_quality,
    dismiss_tag,
    reset_quality,
    set_blur_verdict,
    set_rating,
    set_review_mark,
    update_quality,
)
from app.api.photos.rotation import (
    ROTATE_DIRECTIONS,
    BulkRotateRequest,
    RotateRequest,
    bulk_rotate,
    rotate_photo,
)

router = APIRouter()
# The listing comes first: its GET /stats and /facets must be matched before GET /{photo_id}.
for _part in (listing, export, review, rotation, media, deletion):
    router.include_router(_part.router)
del _part

__all__ = [
    "router",
    "MANUAL_ASSIGNABLE_LABELS", "MAX_BULK_PHOTOS", "MAX_BULK_ROTATE", "MIN_CONFIRM_DELAY_SECONDS", "BulkIdsRequest",
    "BulkDeleteConfirmBody", "BulkDeleteRequestBody", "ConfirmDeleteRequest", "bulk_delete_confirm",
    "bulk_delete_request", "confirm_delete", "request_delete",
    "bad_blur_clause", "list_photos", "photo_facets", "photo_stats",
    "get_focus_point", "get_full_size", "get_photo", "get_preview", "get_thumbnail", "get_video", "reveal_photo",
    "BlurVerdictRequest", "BulkBlurVerdictRequest", "BulkDismissTagRequest", "BulkQualityUpdateRequest",
    "DismissTagRequest", "MarkRequest", "QualityUpdateRequest", "RatingRequest", "bulk_dismiss_tag",
    "bulk_reset_quality", "bulk_set_blur_verdict", "bulk_unmark_delete", "bulk_update_quality", "dismiss_tag",
    "reset_quality", "set_blur_verdict", "set_rating", "set_review_mark", "update_quality",
    "ROTATE_DIRECTIONS", "BulkRotateRequest", "RotateRequest", "bulk_rotate", "rotate_photo",
]
