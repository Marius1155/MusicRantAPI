"""Search-index tasks for single-item changes (a post written or deleted, a profile edited).

These run on the **normal** queue rather than a dedicated one. A `search` queue would mean a
new SQS queue plus `SQS_SEARCH_URL` in config, in Secrets Manager, in the task definition, in
`predefined_queues` and in the worker's `-Q` list - five places it can silently fail to exist,
which is exactly how enrichment broke: `SQS_ENRICHMENT_URL` was empty, `QueueDoesNotExist` got
swallowed by the best-effort wrapper, and covers stopped enriching for weeks with nothing in
any log. The volume here is human-rate, so the isolation would buy nothing.

Bulk catalog work does NOT come through here. The biweekly MusicBrainz dump rewrites tens of
thousands of rows and is indexed inline in `import_tasks`, straight from the ids derivation
already produced - fanning that out into per-row messages would be absurd.

Every task is *sync-by-id*: it makes the index match Postgres for that id, so create, edit and
delete are the same call and a caller cannot pick the wrong one. Tasks retry, because the
failure that matters is a dropped **removal** - a document left behind for deleted content
stays searchable, and for a deleted account that is a privacy problem, not a stale cache.
"""
from __future__ import annotations

import logging

from app.core.database import async_session_factory
from app.core.tasks import run_bg
from app.search import indexing, meili
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)

_RETRY = {"max_retries": 5, "default_retry_delay": 30}


@celery_app.task(name="app.workers.search_tasks.sync_post", bind=True, **_RETRY)
def sync_post(self, review_id: int) -> None:
    """Index or remove one post/review, whichever Postgres says is correct."""
    try:
        run_async(_sync_post(review_id))
    except Exception as exc:
        raise self.retry(exc=exc)


async def _sync_post(review_id: int) -> None:
    async with async_session_factory() as db:
        added, removed = await indexing.sync_posts(db, [review_id])
    logger.debug("sync_post %s: +%d -%d", review_id, added, removed)


@celery_app.task(name="app.workers.search_tasks.sync_user", bind=True, **_RETRY)
def sync_user(self, user_id: int) -> None:
    """Index or remove one user profile, whichever Postgres says is correct."""
    try:
        run_async(_sync_user(user_id))
    except Exception as exc:
        raise self.retry(exc=exc)


async def _sync_user(user_id: int) -> None:
    async with async_session_factory() as db:
        added, removed = await indexing.sync_users(db, [user_id])
    logger.debug("sync_user %s: +%d -%d", user_id, added, removed)


# Account deletion needs no task of its own: sync_user already removes the profile document,
# because is_indexable_user goes false the moment deleted_at is set.
#
# Their posts deliberately stay indexed. purge_deleted_accounts scrubs profile PII but keeps
# review/post text, and nothing filters reviews by author status - so a deleted user's posts
# remain visible in the app, and the index must mirror that rather than be more aggressive.
# The rule throughout is that the index matches what Postgres will actually serve. (Retaining
# that text is a known open question in AUDIT_LOG.md; if the answer changes, it changes in
# is_indexable_post and the index follows automatically.)


@celery_app.task(name="app.workers.search_tasks.sync_catalog_row", bind=True, **_RETRY)
def sync_catalog_row(self, content_type: str, entity_id: int) -> None:
    """Index or remove one user-created catalog row.

    Music videos, performances, events and series are created by users a few at a time, so
    they get a task per row like posts and profiles do - unlike the imported catalog, which
    is indexed in bulk from the derivation batches.
    """
    try:
        run_async(_sync_catalog_row(content_type, entity_id))
    except Exception as exc:
        raise self.retry(exc=exc)


async def _sync_catalog_row(content_type: str, entity_id: int) -> None:
    async with async_session_factory() as db:
        added, removed = await indexing.sync_catalog(db, content_type, [entity_id])
    logger.debug("sync_catalog_row %s %s: +%d -%d", content_type, entity_id, added, removed)


@celery_app.task(name="app.workers.search_tasks.sync_song_merge", bind=True, **_RETRY)
def sync_song_merge(self, winner_id: int, loser_id: int) -> None:
    """Re-sync both sides of a song merge.

    The loser row was deleted, so sync_catalog resolves it to a document removal; the winner
    is re-indexed because it absorbed the loser's placements. Retried rather than
    best-effort: a surviving document for a deleted song ranks and then hydrates to nothing.
    """
    try:
        run_async(_sync_song_merge(winner_id, loser_id))
    except Exception as exc:
        raise self.retry(exc=exc)


async def _sync_song_merge(winner_id: int, loser_id: int) -> None:
    async with async_session_factory() as db:
        added, removed = await indexing.sync_catalog(db, "songs", [winner_id, loser_id])
    logger.info("sync_song_merge %s<-%s: +%d -%d", winner_id, loser_id, added, removed)


# Enqueue helpers. Call sites use these rather than .delay directly, matching
# enqueue_push / enqueue_artist_rating_recompute elsewhere, and so the "is search even
# configured?" check lives in one place instead of at every write site. With no
# MEILISEARCH_URL the tasks would run and do nothing, so skipping the enqueue saves a
# pointless SQS round trip per post and profile edit.

def enqueue_post_sync(review_id: int) -> None:
    if meili.enabled():
        run_bg(sync_post.delay, review_id)


def enqueue_user_sync(user_id: int) -> None:
    if meili.enabled():
        run_bg(sync_user.delay, user_id)


def enqueue_song_merge_sync(winner_id: int, loser_id: int) -> None:
    if meili.enabled():
        run_bg(sync_song_merge.delay, winner_id, loser_id)


def enqueue_catalog_row_sync(content_type: str, entity_id: int) -> None:
    if meili.enabled():
        run_bg(sync_catalog_row.delay, content_type, entity_id)
