"""Lambda consumer for the enrichment SQS queue (Apple lookups, cover + artist photos).

Replaces the Celery enrichment worker pool. One message = one job:
{"task": "enrich_song" | "enrich_album" | "upload_album_cover" | "fetch_artist_photo",
 "id": <int>}.

Retry semantics: throttle/transient errors are reported as batch-item failures so SQS
redelivers them after the queue's visibility timeout (the coarse equivalent of Celery's
self.retry countdown). Terminal misses (row gone, no token-less hard error) return clean
so the message is deleted. The Apple rate is bounded by the Valkey token bucket inside
the task bodies plus this function's reserved concurrency.
"""
from __future__ import annotations

import asyncio
import json
import logging

import app_secret

app_secret.load()  # before anything imports app.core.config

from app.core.database import dispose_engines  # noqa: E402
from app.core.redis import dispose_redis  # noqa: E402
from app.integrations.apple_music import AppleRateLimited  # noqa: E402
from app.imports.musicbrainz.covers import CoverUploadError  # noqa: E402
from app.services.artist_photo import AppleThrottled, run_artist_photo_enrichment  # noqa: E402
from app.services.media_uploads import RemoteFetchError  # noqa: E402
from app.workers.apple_tasks import (  # noqa: E402
    _Throttled,
    _enrich_album_async,
    _enrich_song_async,
)
from app.workers.cover_tasks import _upload_album_cover_async  # noqa: E402

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Exceptions that mean "not now, try again" -> let SQS redeliver.
_RETRYABLE = (_Throttled, AppleThrottled, AppleRateLimited, CoverUploadError, RemoteFetchError)


async def _dispatch(task: str, object_id: int) -> None:
    """Run one task, then release the pooled connections it opened.

    The handler calls asyncio.run() once per SQS record, so the pools must not outlive the
    loop: asyncpg and redis.asyncio both bind a pooled connection to the loop that opened
    it, and the second record in a batch would otherwise die on "Event loop is closed".
    """
    try:
        if task == "enrich_song":
            await _enrich_song_async(object_id)
        elif task == "enrich_album":
            await _enrich_album_async(object_id)
        elif task == "upload_album_cover":
            await _upload_album_cover_async(object_id)
        elif task == "fetch_artist_photo":
            await run_artist_photo_enrichment(object_id, throttle=True)
        else:
            logger.error("unknown enrichment task %r; dropping", task)
    finally:
        try:
            await dispose_engines()
        finally:
            await dispose_redis()


def handler(event, context):
    failures = []
    for record in event.get("Records", []):
        try:
            body = json.loads(record["body"])
            asyncio.run(_dispatch(body["task"], int(body["id"])))
        except _RETRYABLE as exc:
            logger.info("retrying %s: %s", record.get("messageId"), exc.__class__.__name__)
            failures.append({"itemIdentifier": record["messageId"]})
        except Exception:
            # Bad/undecodable message: log and drop (don't poison the batch forever).
            logger.exception("dropping enrichment message %s", record.get("messageId"))
    return {"batchItemFailures": failures}
