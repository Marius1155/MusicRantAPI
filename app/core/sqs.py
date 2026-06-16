"""Raw SQS producer for work consumed by Lambda (not Celery workers).

The enrichment queue moved off Celery onto an SQS-triggered Lambda, so producers
send a plain JSON body the Lambda can parse directly instead of a kombu/Celery
envelope. Bodies look like {"task": "enrich_song", "id": 123}.
"""
from __future__ import annotations

import json
import logging

import boto3

from app.core.config import settings

logger = logging.getLogger(__name__)

_client = None


def _sqs():
    global _client
    if _client is None:
        _client = boto3.client("sqs", region_name=settings.AWS_REGION)
    return _client


def send_enrichment(task: str, object_id: int) -> None:
    """Enqueue an enrichment job for the Lambda consumer. Best-effort: a read path
    should never break because the queue is unreachable."""
    url = settings.SQS_ENRICHMENT_URL
    if not url:
        logger.debug("enrichment queue not configured; dropping %s(%s)", task, object_id)
        return
    try:
        _sqs().send_message(
            QueueUrl=url,
            MessageBody=json.dumps({"task": task, "id": int(object_id)}),
        )
    except Exception:  # pragma: no cover - fire-and-forget
        logger.warning("failed to enqueue %s(%s)", task, object_id, exc_info=True)
