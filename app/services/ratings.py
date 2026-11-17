"""Rating aggregate maintenance for reviews.

Objects store an overall star_average + a half-star histogram; users store overall +
per-type histograms; each (object, category) keeps a sum/count aggregate. Only a user's
*latest* review of an object counts, so re-review/edit/delete retract the old contribution
and apply the new one. Artist/EventSeries roll-ups are heavier and run async (Celery).
"""
from __future__ import annotations

from datetime import datetime, timezone

from functools import reduce
from operator import add

from sqlalchemy import Numeric, cast, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import Cover, CoverStatus, MusicVideo, PerformanceVideo, music_video_songs, performance_video_artists
from app.models.mixins import build_search_text
from app.models.music import Project, ProjectArtist, Song, SongArtist
from app.models.social import ObjectCategoryRating, SubReview, SubReviewTopic
from app.models.user import User
from app.services.popularity import object_popularity, object_popularity_sql, sync_link_rows

T = SubReviewTopic

REVIEWABLE_TYPES = {"projects", "songs", "covers", "music_videos", "performance_videos", "events"}
# Orderings in a post may also point at artists / event series (not reviewable).
ORDERABLE_TYPES = REVIEWABLE_TYPES | {"artists", "event_series"}

ENTITY_MODELS = {
    "projects": Project,
    "songs": Song,
    "covers": Cover,
    "music_videos": MusicVideo,
    "performance_videos": PerformanceVideo,
    "events": Event,
}

# content_type -> the per-type column prefix on User
USER_TYPE_PREFIX = {
    "projects": "project",
    "songs": "song",
    "music_videos": "music_video",
    "performance_videos": "performance_video",
    "covers": "cover",
    "events": "event",
}

# Allowed sub-rating categories per reviewable type (tweak freely).
TOPICS_BY_TYPE: dict[str, set[SubReviewTopic]] = {
    "projects": {T.COHESION, T.LYRICS, T.PRODUCTION, T.VOCAL_PERFORMANCE, T.ORIGINALITY, T.REPLAY_VALUE, T.CONCEPT},
    "songs": {T.LYRICS, T.PRODUCTION, T.VOCAL_PERFORMANCE, T.HOOK, T.REPLAY_VALUE},
    "covers": {T.COLOR_PALETTE, T.COMPOSITION, T.TYPOGRAPHY, T.CONCEPT},
    "music_videos": {T.DIRECTION, T.VISUALS, T.CONCEPT, T.EDITING, T.SONG_SYNERGY, T.CHOREOGRAPHY},
    "performance_videos": {T.VOCAL_PERFORMANCE, T.STAGE_PRESENCE, T.SETLIST, T.STAGING, T.CHOREOGRAPHY},
    "events": {T.ATMOSPHERE, T.SETLIST, T.PRODUCTION, T.VENUE},
}

_SUFFIXES = ["0_5", "1", "1_5", "2", "2_5", "3", "3_5", "4", "4_5", "5"]
_SUFFIX_VALUE = {
    "0_5": 0.5, "1": 1.0, "1_5": 1.5, "2": 2.0, "2_5": 2.5,
    "3": 3.0, "3_5": 3.5, "4": 4.0, "4_5": 4.5, "5": 5.0,
}
VALID_STARS = set(_SUFFIX_VALUE.values())


def bucket_suffix(stars: float) -> str:
    """Map a star value in {0.5..5.0} to its histogram column suffix."""
    half = round(stars * 2)
    whole, rem = divmod(half, 2)
    return str(whole) if rem == 0 else f"{whole}_5"


def _new_buckets(model, prefix: str, suffix: str, delta: int) -> dict[str, object]:
    """The histogram columns as they will read *after* this adjustment: the touched bucket
    moves, the other nine are the row's current values. Used to derive the average in the
    same UPDATE, since a SET expression otherwise only ever sees the pre-update row."""
    return {
        suf: func.greatest(getattr(model, f"{prefix}_{suf}") + delta, 0)
        if suf == suffix
        else getattr(model, f"{prefix}_{suf}")
        for suf in _SUFFIXES
    }


def _histogram_values(model, prefix: str, suffix: str, delta: int) -> dict:
    """SET values for one atomic histogram adjustment (running total + the one bucket).

    Written as SQL rather than a Python read-modify-write on the loaded row: two concurrent
    reviews of the same object would otherwise both read bucket N and both write N+1, losing
    a rating and leaving star_average derived from a drifted histogram.
    """
    buckets = _new_buckets(model, prefix, suffix, delta)
    return {
        prefix: func.greatest(getattr(model, prefix) + delta, 0),
        f"{prefix}_{suffix}": buckets[suffix],
    }


def _average_sql(buckets: dict):
    """Weighted mean over the post-update bucket values; 0 when the histogram is empty."""
    weighted = reduce(add, (buckets[s] * _SUFFIX_VALUE[s] for s in _SUFFIXES))
    total = reduce(add, (buckets[s] for s in _SUFFIXES))
    return func.coalesce(
        func.round(cast(weighted / func.nullif(total, 0), Numeric), 4), 0.0
    )


def _average(obj, prefix: str) -> float:
    total = 0
    weighted = 0.0
    for suf in _SUFFIXES:
        c = getattr(obj, f"{prefix}_{suf}")
        total += c
        weighted += c * _SUFFIX_VALUE[suf]
    return round(weighted / total, 4) if total else 0.0


# Loading / gating

# includes the two non-reviewable types that may still appear in a post ordering
ORDER_MODELS = {**ENTITY_MODELS, "artists": Artist, "event_series": EventSeries}


def _if_public(entity):
    """A submitted cover that is pending or rejected can't be reviewed or put in an ordering:
    either would publish artwork no admin has approved."""
    if isinstance(entity, Cover) and entity.status != CoverStatus.APPROVED:
        return None
    return entity


async def load_entity(db: AsyncSession, content_type: str, object_id: int):
    model = ENTITY_MODELS.get(content_type)
    if model is None:
        return None
    return _if_public(await db.get(model, object_id))


async def object_exists(db: AsyncSession, content_type: str, object_id: int) -> bool:
    model = ORDER_MODELS.get(content_type)
    if model is None:
        return False
    return _if_public(await db.get(model, object_id)) is not None


def is_released(entity, content_type: str) -> bool:
    """Reviews are gated until the work is out (UTC). Covers have no date -> always allowed."""
    today = datetime.now(timezone.utc).date().isoformat()
    if content_type == "events":
        return not entity.date or entity.date <= today
    release_date = getattr(entity, "release_date", None)
    if release_date:
        return release_date <= today
    return True


# Artist resolution (flatten a review to the artists behind it)

async def resolve_artist_ids(db: AsyncSession, content_type: str, object_id: int) -> set[int]:
    if content_type == "projects":
        rows = await db.execute(select(ProjectArtist.artist_id).where(ProjectArtist.project_id == object_id))
        return set(rows.scalars().all())
    if content_type == "songs":
        rows = await db.execute(select(SongArtist.artist_id).where(SongArtist.song_id == object_id))
        return set(rows.scalars().all())
    if content_type == "performance_videos":
        rows = await db.execute(
            select(performance_video_artists.c.artist_id).where(
                performance_video_artists.c.performance_video_id == object_id
            )
        )
        return set(rows.scalars().all())
    if content_type == "music_videos":
        rows = await db.execute(
            select(SongArtist.artist_id)
            .join(music_video_songs, music_video_songs.c.song_id == SongArtist.song_id)
            .where(music_video_songs.c.music_video_id == object_id)
        )
        return set(rows.scalars().all())
    if content_type == "covers":
        cover = await db.get(Cover, object_id)
        if cover is None:
            return set()
        return await resolve_artist_ids(db, cover.content_type, cover.object_id)
    return set()  # events: roll up to EventSeries instead


# Aggregate apply / retract (overall + per-category). delta is +1 (apply) or -1 (retract).

async def _apply_overall(db: AsyncSession, content_type: str, object_id: int, user: User, stars: float, delta: int) -> None:
    """Move the object's and the user's histograms by one rating, atomically.

    Everything derived from a bucket (the running total, star_average, popularity_score) is
    recomputed inside the same UPDATE from the new bucket values, so a concurrent review
    cannot interleave between the bump and the recompute.
    """
    suffix = bucket_suffix(stars)
    model = ENTITY_MODELS.get(content_type)
    if model is not None:
        values = _histogram_values(model, "reviews_count", suffix, delta)
        values["star_average"] = _average_sql(_new_buckets(model, "reviews_count", suffix, delta))
        # Bump recency only when a review lands; a delete keeps the prior last_reviewed_at so
        # removing an old review doesn't make the object look fresh.
        landed = delta > 0
        if landed:
            values["last_reviewed_at"] = func.now()
        values["popularity_score"] = object_popularity_sql(
            values["reviews_count"], func.now() if landed else model.last_reviewed_at
        )
        # A missing object updates zero rows, matching the old load-then-skip behaviour.
        await db.execute(update(model).where(model.id == object_id).values(**values))

    # Users keep the same histogram twice (overall + per content type) and no average.
    prefix = USER_TYPE_PREFIX[content_type]
    user_values = _histogram_values(User, "reviews_count", suffix, delta)
    user_values.update(_histogram_values(User, f"{prefix}_reviews_count", suffix, delta))
    await db.execute(update(User).where(User.id == user.id).values(**user_values))

    # The object's link rows mirror its popularity so genre/artist lists can rank without
    # touching the entity; move them in the same transaction.
    if model is not None:
        await sync_link_rows(db, content_type, object_id)


async def _apply_categories(db: AsyncSession, content_type: str, object_id: int, pairs, delta: int) -> None:
    """Move each (object, category) aggregate by one sub-rating, atomically.

    Applying uses an upsert so two first-time raters of the same category can't both insert
    (uq_objcatrating would reject the loser) nor both read count=0; retracting is a plain
    UPDATE, since a missing row means there is nothing to take back.
    """
    for topic, stars in pairs:
        amount = cast(float(stars), Numeric)
        if delta > 0:
            new_count = ObjectCategoryRating.count + 1
            new_sum = ObjectCategoryRating.sum_stars + amount
            stmt = (
                pg_insert(ObjectCategoryRating)
                .values(
                    content_type=content_type, object_id=object_id, topic=topic,
                    count=1, sum_stars=amount, star_average=float(stars),
                )
                .on_conflict_do_update(
                    constraint="uq_objcatrating",
                    set_={
                        "count": new_count,
                        "sum_stars": new_sum,
                        "star_average": func.round(cast(new_sum / new_count, Numeric), 4),
                    },
                )
            )
        else:
            new_count = func.greatest(ObjectCategoryRating.count - 1, 0)
            new_sum = func.greatest(ObjectCategoryRating.sum_stars - amount, 0)
            stmt = (
                update(ObjectCategoryRating)
                .where(
                    ObjectCategoryRating.content_type == content_type,
                    ObjectCategoryRating.object_id == object_id,
                    ObjectCategoryRating.topic == topic,
                )
                .values(
                    count=new_count,
                    sum_stars=new_sum,
                    star_average=func.coalesce(
                        func.round(cast(new_sum / func.nullif(new_count, 0), Numeric), 4), 0.0
                    ),
                )
            )
        await db.execute(stmt)


async def apply_contributions(db, content_type, object_id, user, stars, category_pairs) -> None:
    await _apply_overall(db, content_type, object_id, user, float(stars), +1)
    await _apply_categories(db, content_type, object_id, category_pairs, +1)


async def retract_contributions(db, content_type, object_id, user, stars, category_pairs) -> None:
    await _apply_overall(db, content_type, object_id, user, float(stars), -1)
    await _apply_categories(db, content_type, object_id, category_pairs, -1)


async def subreview_pairs(db: AsyncSession, review_id: int) -> list[tuple[SubReviewTopic, float]]:
    """The (topic, stars) of a review's stored sub-ratings, for retraction."""
    rows = await db.execute(select(SubReview.topic, SubReview.stars).where(SubReview.review_id == review_id))
    return [(t, float(s)) for t, s in rows.all()]


async def object_category_ratings(db: AsyncSession, content_type: str, object_id: int) -> list[dict]:
    """Maintained-on-write per-category aggregates for an object (most-rated first), for the
    detail views' category chart. Categories with no ratings are omitted."""
    rows = (await db.execute(
        select(ObjectCategoryRating)
        .where(
            ObjectCategoryRating.content_type == content_type,
            ObjectCategoryRating.object_id == object_id,
            ObjectCategoryRating.count > 0,
        )
        .order_by(ObjectCategoryRating.count.desc(), ObjectCategoryRating.topic)
    )).scalars().all()
    return [
        {"topic": r.topic.value, "star_average": round(float(r.star_average), 2), "count": r.count}
        for r in rows
    ]


# Search text (a review is searchable by its own text + who wrote it + what it reviews)

async def _object_search_text(db: AsyncSession, content_type: str, object_id: int) -> str:
    """The reviewed object's own search_text (title + artist names), so a review is found
    by the album/song it's about. Covers resolve to their parent project."""
    if content_type == "covers":
        cover = await db.get(Cover, object_id)
        if cover is None:
            return ""
        content_type, object_id = cover.content_type, cover.object_id
    model = ORDER_MODELS.get(content_type)
    if model is None or not hasattr(model, "search_text"):
        return ""
    return (await db.scalar(select(model.search_text).where(model.id == object_id))) or ""


async def build_review_search_text(db: AsyncSession, review, author: User) -> str:
    """Searchable text for a review/post: title, author name, the reviewed object's text,
    category topics, then the free-form body + sub-rating notes (high-value tokens first so
    they survive the SEARCH_TEXT_MAX cap)."""
    object_search = ""
    if review.content_type is not None and review.object_id is not None:
        object_search = await _object_search_text(db, review.content_type, review.object_id)
    subs = (await db.execute(
        select(SubReview.topic, SubReview.text).where(SubReview.review_id == review.id)
    )).all()
    topics = " ".join(t.value for t, _ in subs)
    sub_texts = " ".join(text for _, text in subs if text)
    return build_search_text(
        review.title, author.username, author.display_name,
        object_search, topics, review.text, sub_texts,
    )
