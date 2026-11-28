"""Firebase Cloud Messaging (HTTP v1) sender.

firebase_admin is imported lazily so the app boots without it installed or
configured. Sending runs in the sync Celery worker, so the blocking SDK is fine.
"""
from __future__ import annotations

import json
import logging

from app.core.config import settings

logger = logging.getLogger(__name__)

_initialized = False


def _ensure_app() -> bool:
    """Initialise the firebase-admin app once. Returns False if FCM isn't configured."""
    global _initialized
    if _initialized:
        return True
    if not settings.FCM_PROJECT_ID or not (
        settings.FCM_CREDENTIALS_JSON or settings.FCM_CREDENTIALS_PATH
    ):
        return False

    import firebase_admin
    from firebase_admin import credentials

    if settings.FCM_CREDENTIALS_JSON:
        cred = credentials.Certificate(json.loads(settings.FCM_CREDENTIALS_JSON))
    else:
        cred = credentials.Certificate(settings.FCM_CREDENTIALS_PATH)
    if not firebase_admin._apps:
        firebase_admin.initialize_app(cred, {"projectId": settings.FCM_PROJECT_ID})
    _initialized = True
    return True


def send_to_tokens(
    tokens: list[str], title: str, body: str, data: dict | None = None
) -> list[str]:
    """Send to many tokens; return the ones FCM says are dead so we can prune them."""
    if not tokens:
        return []
    if not _ensure_app():
        logger.warning("FCM not configured; dropping push to %d token(s)", len(tokens))
        return []

    from firebase_admin import messaging

    message = messaging.MulticastMessage(
        tokens=list(tokens),
        notification=messaging.Notification(title=title, body=body),
        # FCM data values must be strings.
        data={k: str(v) for k, v in (data or {}).items()},
    )
    try:
        response = messaging.send_each_for_multicast(message)
    except Exception:
        # Alarm markers (M22, infra/ALARMS.md): one line per send, counted by metric filters.
        logger.error("PUSH_RESULT_FAILED tokens=%d error=send_call", len(tokens), exc_info=True)
        raise

    dead: list[str] = []
    failed = 0
    for token, result in zip(tokens, response.responses):
        if result.success:
            continue
        exc = result.exception
        if isinstance(exc, messaging.UnregisteredError):
            dead.append(token)  # app uninstalled or token rotated
        else:
            failed += 1
            logger.warning("FCM send failed for a token: %s", exc)
    # A dead token is normal churn, not a failure; anything else counts against FCM.
    if failed:
        logger.warning("PUSH_RESULT_FAILED tokens=%d failed=%d dead=%d", len(tokens), failed, len(dead))
    else:
        logger.info("PUSH_RESULT_OK tokens=%d dead=%d", len(tokens), len(dead))
    return dead
