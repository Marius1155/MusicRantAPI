"""Merge one song row into another, once an admin has approved it.

MusicBrainz holds several recordings of the same song by the same artist ("Vogue" by Madonna
is 26 rows here). A review points at a single song id, so duplicates split one song's rating
across rows. Merging fixes that, and is destructive, so nothing here runs without approval.

The winner ends up on every project either song appeared on, and its rating aggregates are
**recomputed from the surviving reviews** rather than summed from the two histograms: one
authoritative recount cannot drift, and it resolves the awkward case (a user who reviewed
both songs) for free.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.media import music_video_songs, performance_video_songs
from app.models.music import ProjectSong, Song, SongArtist
from app.models.social import (
    MergeSource, MergeStatus, ObjectCategoryRating, Review, SongMergeRequest, SubReview,
)
from app.services.ratings import _SUFFIXES, _SUFFIX_VALUE, bucket_suffix
from app.services.popularity import object_popularity, sync_link_rows

logger = logging.getLogger(__name__)


class MergeError(Exception):
    """The pair cannot be merged (missing row, same song, already merged)."""


async def _absorb_junctions(db: AsyncSession, winner_id: int, loser_id: int) -> list[int]:
    """Move the loser's placements onto the winner. Returns the project ids it carried.

    The rows are *moved* (UPDATE), not copied-then-deleted. project_songs has a second unique
    constraint on (project_id, disc_number, position), so inserting a winner row while the
    loser's still occupies that slot silently loses the placement to ON CONFLICT DO NOTHING.
    Anything that would collide on (project_id, song_id) - both songs already on the same
    release, e.g. a compilation carrying two versions - is dropped first; the winner's own
    row is the one worth keeping, since it holds the position users already see.
    """
    project_ids = [
        r[0] for r in (await db.execute(
            select(ProjectSong.project_id).where(ProjectSong.song_id == loser_id)
        )).all()
    ]

    # project_songs is a mapped class; the video links are plain association tables.
    await db.execute(
        delete(ProjectSong).where(
            ProjectSong.song_id == loser_id,
            ProjectSong.project_id.in_(
                select(ProjectSong.project_id).where(ProjectSong.song_id == winner_id)
            ),
        )
    )
    await db.execute(
        update(ProjectSong).where(ProjectSong.song_id == loser_id).values(song_id=winner_id)
    )

    for table, owner in (
        (music_video_songs, "music_video_id"),
        (performance_video_songs, "performance_video_id"),
    ):
        await db.execute(
            delete(table).where(
                table.c.song_id == loser_id,
                table.c[owner].in_(
                    select(table.c[owner]).where(table.c.song_id == winner_id)
                ),
            )
        )
        await db.execute(
            update(table).where(table.c.song_id == loser_id).values(song_id=winner_id)
        )
    return project_ids


async def _absorb_artists(db: AsyncSession, winner_id: int, loser_id: int) -> None:
    """Append any artist the loser credited that the winner doesn't already list.

    The winner keeps its own ordering; extras go after it, because (song_id, position) is
    unique and the winner's positions are the ones users have seen.
    """
    winner_artists = {r[0] for r in (await db.execute(
        select(SongArtist.artist_id).where(SongArtist.song_id == winner_id)
    )).all()}
    next_pos = (await db.scalar(
        select(func.coalesce(func.max(SongArtist.position), 0)).where(SongArtist.song_id == winner_id)
    )) or 0
    loser_artists = [r[0] for r in (await db.execute(
        select(SongArtist.artist_id).where(SongArtist.song_id == loser_id).order_by(SongArtist.position)
    )).all()]
    for artist_id in loser_artists:
        if artist_id in winner_artists:
            continue
        next_pos += 1
        winner_artists.add(artist_id)
        await db.execute(
            pg_insert(SongArtist)
            .values(song_id=winner_id, artist_id=artist_id, position=next_pos)
            .on_conflict_do_nothing()
        )


async def _repoint_references(db: AsyncSession, winner_id: int, loser_id: int) -> None:
    """Everything else that names a song by id: post orderings and song rankings, profile
    favourites, and songs shared in messages. Left alone they point at a deleted row and the
    item just vanishes from the post, profile or chat."""
    from app.models.messaging import Message
    from app.models.social import RankedItem
    from app.models.user import ProfileFavorite

    await db.execute(
        update(RankedItem)
        .where(RankedItem.content_type == "songs", RankedItem.object_id == loser_id)
        .values(object_id=winner_id)
    )
    await db.execute(
        update(Message)
        .where(Message.shared_content_type == "songs", Message.shared_object_id == loser_id)
        .values(shared_object_id=winner_id)
    )
    # (user, type, object) is unique: someone who favourited both keeps the winner's row.
    has_winner = select(ProfileFavorite.user_id).where(
        ProfileFavorite.content_type == "songs", ProfileFavorite.object_id == winner_id)
    await db.execute(
        delete(ProfileFavorite).where(
            ProfileFavorite.content_type == "songs", ProfileFavorite.object_id == loser_id,
            ProfileFavorite.user_id.in_(has_winner),
        )
    )
    await db.execute(
        update(ProfileFavorite)
        .where(ProfileFavorite.content_type == "songs", ProfileFavorite.object_id == loser_id)
        .values(object_id=winner_id)
    )


async def _resolve_double_reviews(db: AsyncSession, winner_id: int, loser_id: int | None = None) -> int:
    """One effective rating per user per object: keep each user's newest, supersede the rest.

    Run before the loser's reviews move onto the winner (across both songs): a user who
    reviewed both would otherwise hold two is_latest rows on the winner, which the unique
    index refuses and which would double-count them in the histogram. This is exactly what a re-review does
    (app/api/reviews.py:467), so the older rows are superseded rather than deleted - their
    text stays readable at GET /reviews/{id}/versions, and deleting the newest promotes one
    back automatically.
    """
    rows = (await db.execute(
        select(Review.id, Review.user_id, Review.date_created)
        .where(
            Review.content_type == "songs",
            Review.object_id.in_([winner_id] if loser_id is None else [winner_id, loser_id]),
            Review.is_latest.is_(True),
            Review.is_deleted.is_(False),
        )
        .order_by(Review.user_id, Review.date_created.desc())
    )).all()

    superseded: list[int] = []
    seen: set[int] = set()
    for review_id, user_id, _ in rows:      # newest first within each user
        if user_id in seen:
            superseded.append(review_id)
        else:
            seen.add(user_id)
    if superseded:
        await db.execute(
            update(Review).where(Review.id.in_(superseded)).values(is_latest=False)
        )
    return len(superseded)


async def _recount_song(db: AsyncSession, song_id: int) -> None:
    """Rebuild the song's histogram, average and popularity from its surviving reviews."""
    rows = (await db.execute(
        select(Review.stars, Review.date_created).where(
            Review.content_type == "songs",
            Review.object_id == song_id,
            Review.is_latest.is_(True),
            Review.is_deleted.is_(False),
            Review.stars.is_not(None),
        )
    )).all()

    buckets = {suf: 0 for suf in _SUFFIXES}
    last_reviewed = None
    for stars, created in rows:
        buckets[bucket_suffix(float(stars))] += 1
        if last_reviewed is None or (created and created > last_reviewed):
            last_reviewed = created

    total = sum(buckets.values())
    weighted = sum(buckets[s] * _SUFFIX_VALUE[s] for s in _SUFFIXES)
    values = {f"reviews_count_{suf}": n for suf, n in buckets.items()}
    values["reviews_count"] = total
    values["star_average"] = round(weighted / total, 4) if total else 0.0
    values["last_reviewed_at"] = last_reviewed
    values["popularity_score"] = object_popularity(total, last_reviewed)
    await db.execute(update(Song).where(Song.id == song_id).values(**values))
    await sync_link_rows(db, "songs", song_id)


async def _recount_categories(db: AsyncSession, song_id: int) -> None:
    """Rebuild every per-category aggregate from the surviving sub-ratings."""
    await db.execute(
        delete(ObjectCategoryRating).where(
            ObjectCategoryRating.content_type == "songs",
            ObjectCategoryRating.object_id == song_id,
        )
    )
    rows = (await db.execute(
        select(SubReview.topic, func.count(), func.sum(SubReview.stars))
        .join(Review, Review.id == SubReview.review_id)
        .where(
            Review.content_type == "songs",
            Review.object_id == song_id,
            Review.is_latest.is_(True),
            Review.is_deleted.is_(False),
        )
        .group_by(SubReview.topic)
    )).all()
    for topic, count, total_stars in rows:
        if not count:
            continue
        db.add(ObjectCategoryRating(
            content_type="songs", object_id=song_id, topic=topic,
            count=int(count), sum_stars=total_stars,
            star_average=round(float(total_stars) / int(count), 4),
        ))


async def merge_songs(db: AsyncSession, request: SongMergeRequest, reviewer_id: int | None) -> dict:
    """Fold `loser` into `winner` and stamp the request APPROVED. Caller owns the transaction."""
    winner = await db.get(Song, request.winner_song_id)
    loser = await db.get(Song, request.loser_song_id)
    if winner is None or loser is None:
        raise MergeError("One of the songs no longer exists.")
    if winner.id == loser.id:
        raise MergeError("A song cannot be merged into itself.")

    # Captured before the row goes, so the merge stays reconstructable - and the recording
    # MBID is what keeps re-derivation from recreating the loser.
    absorbed = {
        "musicbrainz_id": loser.musicbrainz_id,
        "isrc": loser.isrc,
        "isrcs": list(loser.isrcs or []),
        "title": loser.title,
        "project_ids": [],
    }

    absorbed["project_ids"] = await _absorb_junctions(db, winner.id, loser.id)
    await _absorb_artists(db, winner.id, loser.id)

    # The loser's ISRCs join the winner's set; the canonical `isrc` column is unique, so the
    # winner keeps its own and the loser's lands in the array.
    merged_isrcs = list(dict.fromkeys([*(winner.isrcs or []), *(loser.isrcs or []),
                                       *([loser.isrc] if loser.isrc else [])]))
    await db.execute(update(Song).where(Song.id == winner.id).values(isrcs=merged_isrcs or None))

    # Before the reviews move: one latest per (user, song) is a unique index (D16), so
    # someone who reviewed both songs must already be down to one when they land together.
    superseded = await _resolve_double_reviews(db, winner.id, loser.id)
    await db.execute(
        update(Review)
        .where(Review.content_type == "songs", Review.object_id == loser.id)
        .values(object_id=winner.id)
    )
    await _repoint_references(db, winner.id, loser.id)

    await db.execute(delete(Song).where(Song.id == loser.id))

    # After the delete, so the recount sees only what survives.
    await _recount_song(db, winner.id)
    await _recount_categories(db, winner.id)

    request.status = MergeStatus.APPROVED
    request.reviewed_by_id = reviewer_id
    request.reviewed_at = datetime.now(timezone.utc)
    request.absorbed = absorbed

    logger.info(
        "merged song %s into %s (%d projects absorbed, %d review(s) superseded)",
        loser.id, winner.id, len(absorbed["project_ids"]), superseded,
    )
    return {"winner_id": winner.id, "loser_id": loser.id, "superseded_reviews": superseded}


async def merged_song_for_recording(db: AsyncSession, recording_mbid: str) -> int | None:
    """The winner a merged-away recording MBID now belongs to, if any.

    Without this the next dump sync recreates the loser (its MBID is free once the row is
    gone) and every merge silently undoes itself.
    """
    return await db.scalar(
        select(SongMergeRequest.winner_song_id)
        .where(
            SongMergeRequest.status == MergeStatus.APPROVED,
            SongMergeRequest.absorbed["musicbrainz_id"].as_string() == recording_mbid,
        )
        .limit(1)
    )
