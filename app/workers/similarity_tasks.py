"""Nightly job (Celery Beat): grow artist similarity from the day's reviews.

Two artists are "similar" when the same users review both. Each night we fold the new
co-review evidence from the last 24h into artist_similarity.score (we *add*, never
replace), then trim each touched artist back to its top-K most-similar.

Counting rule: a user counts once per artist pair, however many of an artist's
songs/albums they review. So we act only on *new* (user, artist) edges formed today;
re-reviewing an already-reviewed artist adds nothing. A new edge (user, A) bridges A
with every other artist that user has reviewed, in both directions.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import islice

from sqlalchemy import bindparam, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.database import async_session_factory
from app.models.artist import Artist, ArtistSimilarity
from app.models.social import Review, ReviewArtist
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)

SIMILARITY_WINDOW_HOURS = 24
SIMILARITY_TOP_K = 50          # similar-artist rows kept per artist
MAX_ARTISTS_PER_USER = 200     # caps one user's influence and the O(new x history) work
_UPSERT_CHUNK = 1000
_TRIM_CHUNK = 500


@celery_app.task(name="app.workers.similarity_tasks.refresh_artist_similarity")
def refresh_artist_similarity() -> None:
    run_async(_refresh_artist_similarity())


async def _refresh_artist_similarity() -> None:
    window_start = datetime.now(timezone.utc) - timedelta(hours=SIMILARITY_WINDOW_HOURS)
    async with async_session_factory() as session:
        new_by_user, history = await _collect_edges(session, window_start)
        if not new_by_user:
            logger.info("artist-similarity: no new (user, artist) edges in the last 24h")
            return

        deltas = pair_deltas(new_by_user, history)
        if not deltas:
            return

        # Degree (distinct reviewers) gains first, so the trim's Jaccard uses fresh
        # denominators. Each new edge adds one distinct reviewer to that artist.
        degree_delta: dict[int, int] = defaultdict(int)
        for new_artists in new_by_user.values():
            for a in new_artists:
                degree_delta[a] += 1

        await _apply_degree_deltas(session, degree_delta)
        await _apply_deltas(session, deltas)
        await _trim_top_k(session, {x for x, _ in deltas})
        await session.commit()
        logger.info(
            "artist-similarity: %d users, %d directed pair updates, %d artists re-degreed",
            len(new_by_user), len(deltas), len(degree_delta),
        )


async def _collect_edges(
    session: AsyncSession, window_start: datetime
) -> tuple[dict[int, set[int]], dict[int, set[int]]]:
    """Return (new_by_user, history) for the users active in the window.

    new_by_user: artists each active user reviewed for the *first time* in the window.
    history:     every artist each of those users has ever reviewed (the bridge targets).
    """
    today = {
        (uid, aid) for uid, aid in (await session.execute(
            select(Review.user_id, ReviewArtist.artist_id)
            .join(ReviewArtist, ReviewArtist.review_id == Review.id)
            .where(Review.date_created >= window_start)
            .distinct()
        )).all()
    }
    if not today:
        return {}, {}

    active_users = {uid for uid, _ in today}
    # Prior edges only for users active today - bounds the scan to their history.
    prior = {
        (uid, aid) for uid, aid in (await session.execute(
            select(Review.user_id, ReviewArtist.artist_id)
            .join(ReviewArtist, ReviewArtist.review_id == Review.id)
            .where(Review.date_created < window_start, Review.user_id.in_(active_users))
            .distinct()
        )).all()
    }

    new_by_user: dict[int, set[int]] = defaultdict(set)
    for edge in today - prior:           # edges seen today with no earlier review
        new_by_user[edge[0]].add(edge[1])

    history: dict[int, set[int]] = defaultdict(set)
    for uid, aid in today | prior:       # everything these users have reviewed
        if uid in new_by_user:
            history[uid].add(aid)
    return new_by_user, history


def pair_deltas(
    new_by_user: dict[int, set[int]], history: dict[int, set[int]]
) -> dict[tuple[int, int], int]:
    """Per user, bridge each new artist with the rest of their history once, and emit
    +1 to both directed rows of every bridged pair. Pure (no I/O) so it's unit-testable."""
    deltas: dict[tuple[int, int], int] = defaultdict(int)
    for user, new_artists in new_by_user.items():
        owned = history.get(user, set())
        if len(owned) > MAX_ARTISTS_PER_USER:
            owned = set(sorted(owned)[:MAX_ARTISTS_PER_USER])
        bridges: set[tuple[int, int]] = set()
        for a in new_artists:
            if a not in owned:
                continue
            for b in owned:
                if a != b:
                    bridges.add((a, b) if a < b else (b, a))
        for x, y in bridges:
            deltas[(x, y)] += 1
            deltas[(y, x)] += 1
    return deltas


def _chunks(items, size):
    it = iter(items)
    while batch := list(islice(it, size)):
        yield batch


async def _apply_degree_deltas(session: AsyncSession, degree_delta: dict[int, int]) -> None:
    """Add today's new distinct reviewers onto each artist's running degree."""
    if not degree_delta:
        return
    table = Artist.__table__
    stmt = (
        update(table)
        .where(table.c.id == bindparam("aid"))
        .values(distinct_reviewers=table.c.distinct_reviewers + bindparam("d"))
    )
    await session.execute(stmt, [{"aid": a, "d": d} for a, d in degree_delta.items()])


async def _apply_deltas(session: AsyncSession, deltas: dict[tuple[int, int], int]) -> None:
    """Add each delta onto the existing score, inserting the pair if it's new."""
    rows = [
        {"artist_id": x, "other_artist_id": y, "score": d}
        for (x, y), d in deltas.items()
    ]
    for chunk in _chunks(rows, _UPSERT_CHUNK):
        stmt = pg_insert(ArtistSimilarity).values(chunk)
        stmt = stmt.on_conflict_do_update(
            constraint="uq_artist_similarity_pair",
            set_={"score": ArtistSimilarity.score + stmt.excluded.score},
        )
        await session.execute(stmt)


def jaccard(count: float, deg_a: int, deg_b: int) -> float:
    """Reference (pure) similarity: the fraction of the two artists' combined reviewer
    crowds that overlaps, count / (deg_a + deg_b - count). 0 if they share no reviewers.
    `jaccard_expr` is the SQL translation of this; keep them in step."""
    denom = deg_a + deg_b - count
    return count / denom if denom > 0 else 0.0


def jaccard_expr(subject, partner):
    """SQL form of jaccard(): normalizes the raw co-review count by both artists' degrees."""
    return ArtistSimilarity.score / func.nullif(
        subject.distinct_reviewers + partner.distinct_reviewers - ArtistSimilarity.score, 0
    )


async def _trim_top_k(session: AsyncSession, artist_ids: set[int]) -> None:
    """Keep only each touched artist's top-K rows by Jaccard (not raw count, so niche
    high-overlap pairs aren't crowded out by superstars)."""
    subject = aliased(Artist)   # the row's artist_id
    partner = aliased(Artist)   # the row's other_artist_id
    for chunk in _chunks(artist_ids, _TRIM_CHUNK):
        ranked = (
            select(
                ArtistSimilarity.id,
                func.row_number().over(
                    partition_by=ArtistSimilarity.artist_id,
                    order_by=jaccard_expr(subject, partner).desc().nullslast(),
                ).label("rn"),
            )
            .join(subject, subject.id == ArtistSimilarity.artist_id)
            .join(partner, partner.id == ArtistSimilarity.other_artist_id)
            .where(ArtistSimilarity.artist_id.in_(chunk))
            .subquery()
        )
        await session.execute(
            delete(ArtistSimilarity).where(
                ArtistSimilarity.id.in_(
                    select(ranked.c.id).where(ranked.c.rn > SIMILARITY_TOP_K)
                )
            )
        )
