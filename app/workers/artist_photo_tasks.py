"""Lazy artist-photo enrichment, enqueued when an artist is first viewed (Apple -> Cloudinary)."""
from __future__ import annotations

from datetime import datetime

from app.core.config import settings
from app.core.sqs import send_enrichment
from app.integrations.apple_music import AppleRateLimited
from app.integrations.cloudinary_uploads import CloudinaryError
from app.services.artist_photo import (
    AppleThrottled,
    artist_photo_due,
    run_artist_photo_enrichment,
)
from app.workers.celery_app import celery_app, run_async


def enqueue_artist_photo(
    artist_id: int,
    checked_at: datetime | None = None,
    has_photo: bool = False,
    force: bool = False,
) -> None:
    if force or artist_photo_due(checked_at, has_photo):
        if settings.JOBS_VIA_CELERY:
            fetch_artist_photo.delay(artist_id)
        else:
            send_enrichment("fetch_artist_photo", artist_id)


@celery_app.task(
    bind=True, name="app.workers.artist_photo_tasks.fetch_artist_photo", max_retries=20
)
def fetch_artist_photo(self, artist_id: int) -> None:
    try:
        run_async(run_artist_photo_enrichment(artist_id, throttle=True))
    except AppleThrottled:
        raise self.retry(countdown=2)
    except AppleRateLimited:
        raise self.retry(countdown=30)
    except CloudinaryError as exc:
        raise self.retry(countdown=30, exc=exc)
