"""Rating aggregate maintenance for reviews.

Objects store an overall star_average + a half-star histogram; users store overall +
per-type histograms; each (object, category) keeps a sum/count aggregate. Only a user's
*latest* review of an object counts, so re-review/edit/delete retract the old contribution
and apply the new one. Artist/EventSeries roll-ups are heavier and run async (Celery).
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import Cover, MusicVideo, PerformanceVideo, music_video_songs, performance_video_artists
from app.models.mixins import build_search_text
from app.models.music import Project, ProjectArtist, Song, SongArtist
from app.models.social import ObjectCategoryRating, SubReview, SubReviewTopic
from app.models.user import User
from app.services.popularity import object_popularity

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


def _adjust(obj, prefix: str, suffix: str, delta: int) -> None:
    setattr(obj, prefix, max(0, getattr(obj, prefix) + delta))
    bucket = f"{prefix}_{suffix}"
    setattr(obj, bucket, max(0, getattr(obj, bucket) + delta))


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


async def load_entity(db: AsyncSession, content_type: str, object_id: int):
    model = ENTITY_MODELS.get(content_type)
    if model is None:
        return None
    return await db.get(model, object_id)


async def object_exists(db: AsyncSession, content_type: str, object_id: int) -> bool:
    model = ORDER_MODELS.get(content_type)
    if model is None:
        return False
    return await db.get(model, object_id) is not None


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
    entity = await load_entity(db, content_type, object_id)
    suffix = bucket_suffix(stars)
    if entity is not None:
        _adjust(entity, "reviews_count", suffix, delta)
        entity.star_average = _average(entity, "reviews_count")
        # Bump recency only when a review lands (delta > 0); a delete keeps the prior
        # last_reviewed_at so removing an old review doesn't make the object look fresh.
        if delta > 0:
            entity.last_reviewed_at = datetime.now(timezone.utc)
        entity.popularity_score = object_popularity(entity.reviews_count, entity.last_reviewed_at)
    _adjust(user, "reviews_count", suffix, delta)
    prefix = USER_TYPE_PREFIX[content_type]
    _adjust(user, f"{prefix}_reviews_count", suffix, delta)


async def _apply_categories(db: AsyncSession, content_type: str, object_id: int, pairs, delta: int) -> None:
    for topic, stars in pairs:
        row = await db.scalar(
            select(ObjectCategoryRating).where(
                ObjectCategoryRating.content_type == content_type,
                ObjectCategoryRating.object_id == object_id,
                ObjectCategoryRating.topic == topic,
            )
        )
        if row is None:
            if delta < 0:
                continue
            # explicit zeros: column defaults only apply at flush, but we mutate now
            row = ObjectCategoryRating(
                content_type=content_type, object_id=object_id, topic=topic,
                count=0, sum_stars=0, star_average=0.0,
            )
            db.add(row)
        row.count = max(0, row.count + delta)
        row.sum_stars = max(0.0, float(row.sum_stars) + delta * float(stars))
        row.star_average = round(float(row.sum_stars) / row.count, 4) if row.count else 0.0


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
