"""Posts, replies, and reviews - all one Review row, Twitter-style.

A post/reply carries text + (an ordering XOR media); a review carries stars + optional
title/text/sub-ratings + (for project reviews) a song ranking. Re-reviewing an object
(DEAFENING only; other tiers must delete first) supersedes the old one (is_latest); editing is allowed for 5 min (1h for LOUD/DEAFENING),
then delete-only. Object
and user rating aggregates update in the request tx; artist/series roll-ups go async.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, delete, exists, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user, get_current_user_optional
from app.core.config import settings
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.integrations import s3_media
from app.services import media_uploads, video_jobs
from app.models.event import Event
from app.models.mixins import build_search_text
from app.models.music import ProjectSong, Song
from app.models.social import (
    Bookmark, MediaKind, RankedItem, RankedList, Review, ReviewArtist, ReviewMedia, ReviewMention,
    SubReview, SubReviewTopic, review_likes,
)
from app.models.user import SubscriptionTier, User, user_follows
from app.schemas.common import Colors12
from app.schemas.review import (
    CreatePostRequest, CreateReviewRequest, EditPostRequest, EditReviewRequest, GifRef, LikedBy,
    MediaResponse, MentionOut, MediaUploadRequest, MediaUploadResponse, ObjectReviewsResponse,
    MyReviewResponse, OrderingItemResponse, PostAuthor, PostMediaIn, RepliesResponse, ReplyItem,
    ReviewHistoryResponse, ReviewResponse, ReviewVersionsResponse,
    SignedUpload, SongRankingEntry, SongRankingResponse, SubReviewResponse,
)
from app.workers import search_tasks
from app.services import ratings
from app.services.catalog.orderings import resolve_orderings
from app.services.profile_colors import effective_theme_colors
from app.services.ranking import rank_reviews
from app.services.affinity import bump_user_affinity
from app.services.mentions import sync_review_mentions
from app.services.counters import bump_review_counter
from app.services.popularity import hot_score
from app.services.relationships import hidden_user_ids_select, is_blocked_either
from app.utils.links import gif_kind
from app.workers.feed_tasks import (
    enqueue_affinity_cache_sync, enqueue_artist_affinity_update,
    enqueue_fanout_network_like, enqueue_fanout_post,
)
from app.workers.notification_tasks import (
    enqueue_like_notification, enqueue_mention_notification, enqueue_reply_notification,
    enqueue_repost_notification,
)
from app.workers.rating_tasks import enqueue_artist_rating_recompute, enqueue_series_rating_recompute

logger = logging.getLogger(__name__)

router = APIRouter(tags=["reviews"])

EDIT_WINDOWS = {
    SubscriptionTier.FREE: timedelta(minutes=5),
    SubscriptionTier.BASIC: timedelta(hours=1),
    SubscriptionTier.PRO: timedelta(hours=1),
}


def _text_limit(user: User, is_review: bool) -> int:
    tier = user.subscription_tier
    if is_review:
        return {
            SubscriptionTier.FREE: settings.REVIEW_TEXT_LIMIT_FREE,
            SubscriptionTier.BASIC: settings.REVIEW_TEXT_LIMIT_LOUD,
            SubscriptionTier.PRO: settings.REVIEW_TEXT_LIMIT_DEAFENING,
        }[tier]
    return {
        SubscriptionTier.FREE: settings.POST_TEXT_LIMIT_FREE,
        SubscriptionTier.BASIC: settings.POST_TEXT_LIMIT_LOUD,
        SubscriptionTier.PRO: settings.POST_TEXT_LIMIT_DEAFENING,
    }[tier]


def _enforce_text_limit(text: str, user: User, is_review: bool) -> None:
    if len(text) > _text_limit(user, is_review):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Text exceeds your tier's limit of {_text_limit(user, is_review)} characters.",
        )


def _kind(review: Review) -> str:
    if review.repost_of_id is not None:
        return "repost"
    if review.content_type is not None:
        return "review"
    return "reply" if review.parent_id is not None else "post"


def _post_author(user: User | None) -> PostAuthor | None:
    if user is None:
        return None
    return PostAuthor(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        profile_picture=user.profile_picture,
        subscription_tier=user.subscription_tier.value,
        is_founder=user.is_founder,
        colors=Colors12(**effective_theme_colors(user)),
    )


def _version_conds(review: Review) -> list:
    """Live reviews by the same author of the same object (served by ix_reviews_user_object)."""
    return [
        Review.user_id == review.user_id,
        Review.content_type == review.content_type,
        Review.object_id == review.object_id,
        Review.is_deleted.is_(False),
    ]


def can_rereview(user: User) -> bool:
    return user.subscription_tier == SubscriptionTier.PRO


async def build_review_response(
    db: AsyncSession, review: Review, viewer: User | None = None,
    with_repost: bool = True, with_parent: bool = True,
    liked_by: LikedBy | None = None,
) -> ReviewResponse:
    """One post as the client sees it. Lists go through build_review_responses instead."""
    return (await build_review_responses(
        db, [review], viewer, with_repost=with_repost, with_parent=with_parent,
        liked_by={review.id: liked_by} if liked_by is not None else None,
    ))[0]


async def build_review_responses(
    db: AsyncSession, reviews: list[Review], viewer: User | None = None, *,
    with_repost: bool = True, with_parent: bool = True,
    liked_by: dict[int, LikedBy] | None = None,
) -> list[ReviewResponse]:
    """Every post in `reviews` as the client sees it, in the order given.

    Each part (media, ratings, mentions, authors, the viewer's own state...) is fetched once
    for the whole list. Built one post at a time, a 30-post page was about 360 statements and
    one API process topped out near 9 feed pages a second.
    """
    if not reviews:
        return []

    # A repost's original and a reply's parent ride along, built shallow.
    embed_ids = set()
    for r in reviews:
        if with_repost and r.repost_of_id is not None:
            embed_ids.add(r.repost_of_id)
        if with_parent and r.parent_id is not None:
            embed_ids.add(r.parent_id)
    embedded: dict[int, Review] = {}
    if embed_ids:
        embedded = {
            row.id: row
            for row in (await db.execute(select(Review).where(Review.id.in_(embed_ids)))).scalars()
        }
    every: dict[int, Review] = {**embedded, **{r.id: r for r in reviews}}
    ids = list(every)

    media: dict[int, list] = defaultdict(list)
    for m in (await db.execute(
        select(ReviewMedia).where(ReviewMedia.review_id.in_(ids))
        .order_by(ReviewMedia.review_id, ReviewMedia.position)
    )).scalars():
        media[m.review_id].append(m)

    subs: dict[int, list] = defaultdict(list)
    for sr in (await db.execute(
        select(SubReview).where(SubReview.review_id.in_(ids))
        .order_by(SubReview.review_id, SubReview.position)
    )).scalars():
        subs[sr.review_id].append(sr)

    ranked: dict[int, list] = defaultdict(list)
    list_ids = {r.ranked_list_id for r in every.values() if r.ranked_list_id is not None}
    if list_ids:
        for item in (await db.execute(
            select(RankedItem).where(RankedItem.ranked_list_id.in_(list_ids))
            .order_by(RankedItem.ranked_list_id, RankedItem.position)
        )).scalars():
            ranked[item.ranked_list_id].append(item)
    targets = [item for items in ranked.values() for item in items] + [
        SimpleNamespace(content_type=r.content_type, object_id=r.object_id)
        for r in every.values() if r.content_type is not None and r.object_id is not None
    ]
    cards = await resolve_orderings(db, targets) if targets else {}

    mentions: dict[int, list[MentionOut]] = defaultdict(list)
    for m, username, display_name in (await db.execute(
        select(ReviewMention, User.username, User.display_name)
        .join(User, User.id == ReviewMention.mentioned_user_id)
        .where(ReviewMention.review_id.in_(ids))
        .order_by(ReviewMention.review_id, ReviewMention.offset)
    )).all():
        mentions[m.review_id].append(MentionOut(
            user_id=m.mentioned_user_id, username=username, display_name=display_name,
            offset=m.offset, length=m.length,
        ))

    authors = {
        u.id: _post_author(u)
        for u in (await db.execute(
            select(User).where(User.id.in_({r.user_id for r in every.values()}))
        )).scalars()
    }

    liked: set[int] = set()
    reposted: set[int] = set()
    bookmarked: set[int] = set()
    if viewer is not None:
        liked = set((await db.execute(
            select(review_likes.c.review_id)
            .where(review_likes.c.user_id == viewer.id, review_likes.c.review_id.in_(ids))
        )).scalars())
        reposted = set((await db.execute(
            select(Review.repost_of_id)
            .where(Review.repost_of_id.in_(ids), Review.user_id == viewer.id)
        )).scalars())
        bookmarked = set((await db.execute(
            select(Bookmark.review_id)
            .where(Bookmark.user_id == viewer.id, Bookmark.review_id.in_(ids))
        )).scalars())

    # How many live takes the author has on the same object (served by ix_reviews_user_object).
    version_keys = {
        (r.user_id, r.content_type, r.object_id)
        for r in every.values()
        if r.content_type is not None and r.object_id is not None and not r.is_deleted
    }
    versions: dict[tuple, int] = {}
    if version_keys:
        for user_id, content_type, object_id, n in (await db.execute(
            select(Review.user_id, Review.content_type, Review.object_id, func.count())
            .where(
                tuple_(Review.user_id, Review.content_type, Review.object_id).in_(version_keys),
                Review.is_deleted.is_(False),
            )
            .group_by(Review.user_id, Review.content_type, Review.object_id)
        )).all():
            versions[(user_id, content_type, object_id)] = n

    # The author continued it themselves, so the client offers "Show this thread".
    continued: set[int] = set()
    own_reply_keys = {(r.id, r.user_id) for r in reviews if with_parent and r.comments_count > 0}
    if own_reply_keys:
        continued = set((await db.execute(
            select(Review.parent_id)
            .where(
                tuple_(Review.parent_id, Review.user_id).in_(own_reply_keys),
                Review.is_deleted.is_(False),
            )
            .distinct()
        )).scalars())

    def make(review: Review, shallow: bool) -> ReviewResponse:
        ordering = None
        if review.ranked_list_id is not None:
            ordering = [
                OrderingItemResponse(position=i.position, content_type=i.content_type,
                                     object_id=i.object_id, description=i.description,
                                     object=cards.get((i.content_type, i.object_id)))
                for i in ranked.get(review.ranked_list_id, [])
            ]
        reviewed_object = None
        if review.content_type is not None and review.object_id is not None:
            reviewed_object = cards.get((review.content_type, review.object_id))
        repost_of = parent = None
        if not shallow:
            if with_repost and review.repost_of_id in embedded:
                repost_of = make(embedded[review.repost_of_id], shallow=True)
            if with_parent and review.parent_id in embedded:
                parent = make(embedded[review.parent_id], shallow=True)
        versions_count = 1
        if review.content_type is not None and not review.is_deleted:
            versions_count = versions.get((review.user_id, review.content_type, review.object_id)) or 1
        return ReviewResponse(
            id=review.id,
            user_id=review.user_id,
            author=authors.get(review.user_id),
            kind=_kind(review),
            stars=float(review.stars) if review.stars is not None else None,
            # The column allows NULL (older rows); the response does not.
            title=review.title or "",
            text=review.text,
            content_type=review.content_type,
            object_id=review.object_id,
            reviewed_object=reviewed_object,
            parent_id=review.parent_id,
            root_id=review.root_id,
            repost_of_id=review.repost_of_id,
            is_latest=review.is_latest,
            is_deleted=review.is_deleted,
            versions_count=versions_count,
            likes_count=review.likes_count,
            comments_count=review.comments_count,
            reposts_count=review.reposts_count,
            bookmarks_count=review.bookmarks_count,
            date_created=review.date_created,
            date_updated=review.date_updated,
            media=[MediaResponse(id=m.id, kind=m.kind, url=m.url, width=m.width, height=m.height,
                                 poster_url=m.poster_url, gif_id=m.gif_id) for m in media.get(review.id, [])],
            ordering=ordering,
            subreviews=[
                SubReviewResponse(topic=s.topic, stars=float(s.stars), text=s.text, position=s.position)
                for s in subs.get(review.id, [])
            ],
            repost_of=repost_of,
            parent=parent,
            liked_by=None if shallow or liked_by is None else liked_by.get(review.id),
            mentions=mentions.get(review.id, []),
            liked=review.id in liked,
            reposted=review.id in reposted,
            bookmarked=review.id in bookmarked,
            author_replied=not shallow and with_parent and review.id in continued,
        )

    return [make(r, shallow=False) for r in reviews]


# Media upload

@router.post(
    "/posts/media/upload-url",
    response_model=MediaUploadResponse,
    dependencies=[Depends(rate_limit(20, 300, "postmediaupload"))],
)
async def post_media_upload_url(
    body: MediaUploadRequest,
    current_user: User = Depends(get_current_user),
):
    """A presigned PUT per photo/video, minted before the post exists."""
    items = []
    for item in body.items:
        ticket = await media_uploads.presign(
            current_user.id, item.content_type, item.size, video=item.kind == "video"
        )
        items.append(SignedUpload(
            token=ticket.media_token, kind=item.kind, upload_url=ticket.upload_url,
            headers=ticket.headers, expires_in=ticket.expires_in,
        ))
    return MediaUploadResponse(items=items)


async def _resolve_items(
    db: AsyncSession, user: User, items: list[PostMediaIn], existing: dict[int, ReviewMedia] | None = None,
) -> list[dict]:
    """Mixed photos/videos in order. New photos are stored (and removed again if a later item
    fails); videos come from finished jobs; `keep` points at one of [existing]."""
    media: list[dict] = []
    stored: list[str] = []
    try:
        for position, item in enumerate(items):
            if item.keep is not None:
                row = (existing or {}).get(item.keep)
                if row is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "That media isn't on this post.")
                media.append({"keep": row, "position": position})
            elif item.video_job is not None:
                job = await video_jobs.take_ready(db, item.video_job, user.id, "post")
                media.append({"kind": MediaKind.VIDEO, "url": job.url, "public_id": job.prefix,
                              "width": job.width, "height": job.height, "poster_url": job.poster_url,
                              "position": position})
            else:
                prefix = s3_media.post_prefix(user.id, item.photo)
                result = await media_uploads.confirm(
                    role="post", prefix=prefix, user_id=user.id, token=item.photo, current_url=None,
                )
                stored.append(prefix)
                media.append({"kind": MediaKind.IMAGE, "url": result.url, "public_id": prefix,
                              "width": result.width, "height": result.height, "position": position})
    except HTTPException:
        for prefix in stored:
            await s3_media.delete_media(prefix)
        raise
    return media


def _gif_media(gif: GifRef) -> dict:
    return {"kind": MediaKind.GIF, "url": gif.url, "public_id": None, "width": gif.width,
            "height": gif.height, "gif_id": gif.gif_id,
            "poster_url": gif.still_url if gif_kind(gif.gif_id) == "clip" else None}


async def _resolve_media(db: AsyncSession, user: User, body: CreatePostRequest) -> list[dict]:
    """Turn the uploaded tokens into stored renditions. Anything already written is removed
    if a later item fails, so a rejected post leaves nothing behind."""
    if body.media:
        return await _resolve_items(db, user, body.media)
    media: list[dict] = []
    stored: list[str] = []  # prefixes to unwind on failure

    try:
        if body.gif is not None:
            # Hot-linked from GIPHY/KLIPY, nothing of ours to store.
            media.append(_gif_media(body.gif))
        elif body.video_job is not None:
            # Transcoded and frame-moderated already (POST /videos), so it goes up playable.
            job = await video_jobs.take_ready(db, body.video_job, user.id, "post")
            media.append({"kind": MediaKind.VIDEO, "url": job.url, "public_id": job.prefix,
                          "width": job.width, "height": job.height, "poster_url": job.poster_url})
        elif body.video is not None:
            # Transcode is queued, not awaited: the clip appears when MediaConvert finishes and
            # the captured frames are moderated then (MEDIA_S3_PLAN.md 5). Dimensions arrive
            # with the poster, so 0 means "use the default placeholder ratio for now".
            prefix = s3_media.post_prefix(user.id, body.video)
            url = await media_uploads.start_video(
                prefix=prefix, user_id=user.id, token=body.video,
            )
            stored.append(prefix)
            media.append({"kind": MediaKind.VIDEO, "url": url, "public_id": prefix,
                          "width": 0, "height": 0})
        elif body.photos:
            for position, token in enumerate(body.photos):
                prefix = s3_media.post_prefix(user.id, token)
                result = await media_uploads.confirm(
                    role="post", prefix=prefix, user_id=user.id, token=token, current_url=None,
                )
                stored.append(prefix)
                media.append({"kind": MediaKind.IMAGE, "url": result.url, "public_id": prefix,
                              "width": result.width, "height": result.height, "position": position})
    except HTTPException:
        for prefix in stored:
            await s3_media.delete_media(prefix)
        raise
    return media


async def _create_ordering(db: AsyncSession, items: list[tuple[str, int, str]]) -> int:
    """items = [(content_type, object_id, description), ...] in order. Returns ranked_list_id."""
    rl = RankedList()
    db.add(rl)
    await db.flush()
    for pos, (ct, oid, desc) in enumerate(items, start=1):
        db.add(RankedItem(ranked_list_id=rl.id, position=pos, content_type=ct, object_id=oid, description=desc))
    return rl.id


# Create post / reply

@router.post(
    "/posts",
    response_model=ReviewResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(30, 300, "createpost"))],
)
async def create_post(
    body: CreatePostRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _enforce_text_limit(body.text, current_user, is_review=False)

    root_id = None
    parent = None
    body_parent_id = body.parent_id
    if body.parent_id is not None:
        parent = await db.get(Review, body.parent_id)
        if parent is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Parent not found.")
        # replies to a repost attach to the original (replies pool to the original)
        if parent.repost_of_id is not None:
            parent = await db.get(Review, parent.repost_of_id)
            if parent is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Parent not found.")
        if await is_blocked_either(db, current_user.id, parent.user_id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't reply to this.")
        body_parent_id = parent.id
        root_id = parent.root_id or parent.id

    if body.ordering:
        if not settings.ORDERING_MIN_ITEMS <= len(body.ordering) <= settings.ORDERING_MAX_ITEMS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"An ordering needs {settings.ORDERING_MIN_ITEMS}-{settings.ORDERING_MAX_ITEMS} items.")
        for item in body.ordering:
            if not await ratings.object_exists(db, item.content_type, item.object_id):
                raise HTTPException(status.HTTP_404_NOT_FOUND,
                                    f"{item.content_type}#{item.object_id} not found.")

    # Cloudinary reads happen before any DB writes.
    media = await _resolve_media(db, current_user, body)

    review = Review(
        user_id=current_user.id,
        text=body.text,
        parent_id=body_parent_id,
        search_text=build_search_text(body.text, current_user.username, current_user.display_name),
    )
    db.add(review)
    await db.flush()
    review.root_id = root_id  # null for a top-level post
    review.popularity_score = hot_score(0, datetime.now(timezone.utc))

    if body.ordering:
        review.ranked_list_id = await _create_ordering(
            db, [(i.content_type, i.object_id, i.description) for i in body.ordering]
        )
    for pos, m in enumerate(media):
        db.add(ReviewMedia(review_id=review.id, position=m.get("position", pos), kind=m["kind"],
                           url=m["url"], public_id=m["public_id"], width=m["width"], height=m["height"],
                           poster_url=m.get("poster_url"), gif_id=m.get("gif_id")))
    if parent is not None:
        await bump_review_counter(db, parent.id, Review.comments_count, 1)
        # A reply is the strongest engagement signal toward the parent's author.
        await bump_user_affinity(db, current_user.id, parent.user_id, settings.AFFINITY_WEIGHT_COMMENT)

    # The parent's author already gets a reply notification, so don't also mention-ping them.
    mention_notify = []
    if body.mentions:
        exclude = frozenset({parent.user_id}) if parent is not None else frozenset()
        mention_notify = await sync_review_mentions(db, review, current_user, body.mentions, exclude_notify=exclude)

    await db.commit()
    await db.refresh(review)
    search_tasks.enqueue_post_sync(review.id)
    if parent is not None:
        # The response embeds the parent; its session copy predates the atomic UPDATE.
        await db.refresh(parent)
        enqueue_reply_notification(review.id)
        enqueue_affinity_cache_sync(current_user.id)  # affinity toward the parent's author changed
    for uid in mention_notify:
        enqueue_mention_notification(current_user.id, review.id, uid)
    enqueue_fanout_post(review.id)                    # fan posts AND replies out to followers
    return await build_review_response(db, review, current_user)


# Create review

@router.post(
    "/reviews",
    response_model=ReviewResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(30, 300, "createreview"))],
)
async def create_review(
    body: CreateReviewRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _enforce_text_limit(body.text, current_user, is_review=True)

    entity = await ratings.load_entity(db, body.content_type, body.object_id)
    if entity is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Object not found.")
    if not ratings.is_released(entity, body.content_type):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This isn't out yet.")

    # Sub-ratings are a DEAFENING-only feature.
    if body.subreviews:
        if current_user.subscription_tier != SubscriptionTier.PRO:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Category ratings require DEAFENING.")
        allowed = ratings.TOPICS_BY_TYPE.get(body.content_type, set())
        for sr in body.subreviews:
            if sr.topic not in allowed:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    f"{sr.topic.value} is not a category for {body.content_type}.")

    # Optional song ranking (project reviews only).
    ranking_items: list[tuple[str, int, str]] | None = None
    if body.song_ranking is not None:
        song_ids = (await db.execute(
            select(ProjectSong.song_id).where(ProjectSong.project_id == body.object_id)
        )).scalars().all()
        project_songs = set(song_ids)
        if len(project_songs) > settings.ORDERING_MAX_ITEMS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "This project has too many songs to rank.")
        if set(body.song_ranking) != project_songs or len(body.song_ranking) != len(set(body.song_ranking)):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "A song ranking must contain each of the project's songs exactly once.")
        ranking_items = [("songs", sid, "") for sid in body.song_ranking]

    # Re-review: supersede the previous latest (retract its contribution).
    previous = await db.scalar(
        select(Review).where(
            Review.user_id == current_user.id,
            Review.content_type == body.content_type,
            Review.object_id == body.object_id,
            Review.is_latest.is_(True),
            Review.is_deleted.is_(False),
        )
    )
    if previous is not None:
        if not can_rereview(current_user):
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "You've already reviewed this. Delete that review to write a new one.")
        if float(previous.stars) == float(body.stars):
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "That's the same rating as your last review. Pick a different one.")
        prev_pairs = await ratings.subreview_pairs(db, previous.id)
        await ratings.retract_contributions(
            db, body.content_type, body.object_id, current_user, float(previous.stars), prev_pairs
        )
        previous.is_latest = False

    review = Review(
        user_id=current_user.id,
        stars=body.stars,
        title=body.title,
        text=body.text,
        content_type=body.content_type,
        object_id=body.object_id,
        is_latest=True,
    )
    db.add(review)
    try:
        await db.flush()
    except IntegrityError as exc:
        # Another request for the same review won the race (a double tap, a retry): the
        # unique index (D16) refused this one, so nothing is counted twice.
        await db.rollback()
        if "uq_reviews_one_latest" in str(exc.orig):
            raise HTTPException(status.HTTP_409_CONFLICT, "That review was already posted.")
        raise
    review.popularity_score = hot_score(0, datetime.now(timezone.utc))

    category_pairs = []
    if body.subreviews:
        for pos, sr in enumerate(body.subreviews, start=1):
            db.add(SubReview(review_id=review.id, topic=sr.topic, stars=sr.stars, text=sr.text, position=pos))
            category_pairs.append((sr.topic, float(sr.stars)))
    if ranking_items is not None:
        review.ranked_list_id = await _create_ordering(db, ranking_items)

    artist_ids = await ratings.resolve_artist_ids(db, body.content_type, body.object_id)
    for aid in artist_ids:
        db.add(ReviewArtist(review_id=review.id, artist_id=aid))

    await ratings.apply_contributions(
        db, body.content_type, body.object_id, current_user, float(body.stars), category_pairs
    )

    series_ids = set()
    if body.content_type == "events" and getattr(entity, "series_id", None):
        series_ids.add(entity.series_id)

    review.search_text = await ratings.build_review_search_text(db, review, current_user)

    mention_notify = []
    if body.mentions:
        mention_notify = await sync_review_mentions(db, review, current_user, body.mentions)

    await db.commit()
    await db.refresh(review)
    search_tasks.enqueue_post_sync(review.id)
    if previous is not None:
        search_tasks.enqueue_post_sync(previous.id)  # superseded: drops out of search

    enqueue_artist_rating_recompute(artist_ids)
    enqueue_series_rating_recompute(series_ids)
    enqueue_artist_affinity_update(current_user.id, artist_ids)
    for uid in mention_notify:
        enqueue_mention_notification(current_user.id, review.id, uid)
    enqueue_fanout_post(review.id)
    return await build_review_response(db, review, current_user)


# Song ranking scaffold (prepopulated, not persisted)

@router.get("/projects/{project_id}/song-ranking", response_model=SongRankingResponse)
async def song_ranking_scaffold(
    project_id: int,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Songs in track order, for the client to drag-reorder and submit with a project review."""
    rows = (await db.execute(
        select(ProjectSong.song_id, Song.title)
        .join(Song, Song.id == ProjectSong.song_id)
        .where(ProjectSong.project_id == project_id)
        .order_by(ProjectSong.disc_number, ProjectSong.position)
    )).all()
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found or has no songs.")
    if len(rows) > settings.ORDERING_MAX_ITEMS:
        raise HTTPException(status.HTTP_409_CONFLICT, "This project has too many songs to rank.")
    return SongRankingResponse(
        project_id=project_id,
        items=[SongRankingEntry(position=i, song_id=sid, title=title) for i, (sid, title) in enumerate(rows, start=1)],
    )


# Edit (5 min, or 1h for paid tiers)

def _ensure_owner_and_window(review: Review, user: User) -> None:
    if review.user_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your content.")
    if review.is_deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Deleted.")
    window = EDIT_WINDOWS[user.subscription_tier]
    if datetime.now(timezone.utc) - review.date_created > window:
        label = "1-hour" if window >= timedelta(hours=1) else "5-minute"
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"The {label} edit window has passed; you can delete it.")


@router.patch("/posts/{review_id}", response_model=ReviewResponse)
async def edit_post(
    review_id: int,
    body: EditPostRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    review = await db.get(Review, review_id)
    if review is None or review.content_type is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Post not found.")
    _ensure_owner_and_window(review, current_user)
    _enforce_text_limit(body.text, current_user, is_review=False)

    removed_prefixes: list[str] = []
    if body.media is not None or body.gif is not None:
        has_new_media = bool(body.media) or body.gif is not None
        if has_new_media and review.ranked_list_id is not None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "A post may have either an ordering or media, not both.")
        if not body.text.strip() and not has_new_media and review.ranked_list_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A post needs text, an ordering, or media.")
        rows = (await db.execute(select(ReviewMedia).where(ReviewMedia.review_id == review.id))).scalars().all()
        existing = {m.id: m for m in rows}
        if body.gif is not None:
            new_media = [{**_gif_media(body.gif), "position": 0}]
        else:
            new_media = await _resolve_items(db, current_user, body.media or [], existing)
        kept = {m["keep"].id for m in new_media if "keep" in m}
        for row in rows:
            if row.id not in kept:
                if row.public_id:
                    removed_prefixes.append(row.public_id)
                await db.delete(row)
        for m in new_media:
            if "keep" in m:
                m["keep"].position = m["position"]
            else:
                db.add(ReviewMedia(review_id=review.id, position=m["position"], kind=m["kind"], url=m["url"],
                                   public_id=m["public_id"], width=m["width"], height=m["height"],
                                   poster_url=m.get("poster_url"), gif_id=m.get("gif_id")))
    elif not body.text.strip():
        has_media = await db.scalar(select(ReviewMedia.id).where(ReviewMedia.review_id == review.id).limit(1))
        if has_media is None and review.ranked_list_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A post needs text, an ordering, or media.")

    review.text = body.text
    review.search_text = build_search_text(body.text, current_user.username, current_user.display_name)
    mention_notify = []
    if body.mentions is not None:
        mention_notify = await sync_review_mentions(db, review, current_user, body.mentions)
    await db.commit()
    await db.refresh(review)
    # Only once the edit is saved: the removed pieces' files go too.
    for prefix in removed_prefixes:
        await s3_media.delete_media(prefix)
    search_tasks.enqueue_post_sync(review.id)
    for uid in mention_notify:
        enqueue_mention_notification(current_user.id, review.id, uid)
    return await build_review_response(db, review, current_user)


@router.patch("/reviews/{review_id}", response_model=ReviewResponse)
async def edit_review(
    review_id: int,
    body: EditReviewRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    review = await db.get(Review, review_id)
    if review is None or review.content_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review not found.")
    _ensure_owner_and_window(review, current_user)
    if not review.is_latest:
        raise HTTPException(status.HTTP_409_CONFLICT, "This review was superseded by a newer one.")
    if body.text is not None:
        _enforce_text_limit(body.text, current_user, is_review=True)

    rating_change = body.stars is not None or body.subreviews is not None
    if rating_change:
        if body.subreviews and current_user.subscription_tier != SubscriptionTier.PRO:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Category ratings require DEAFENING.")
        if body.subreviews:
            allowed = ratings.TOPICS_BY_TYPE.get(review.content_type, set())
            for sr in body.subreviews:
                if sr.topic not in allowed:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                        f"{sr.topic.value} is not a category for {review.content_type}.")
        old_pairs = await ratings.subreview_pairs(db, review.id)
        await ratings.retract_contributions(
            db, review.content_type, review.object_id, current_user, float(review.stars), old_pairs
        )
        if body.stars is not None:
            review.stars = body.stars
        new_pairs = old_pairs
        if body.subreviews is not None:
            await db.execute(delete(SubReview).where(SubReview.review_id == review.id))
            new_pairs = []
            for pos, sr in enumerate(body.subreviews, start=1):
                db.add(SubReview(review_id=review.id, topic=sr.topic, stars=sr.stars, text=sr.text, position=pos))
                new_pairs.append((sr.topic, float(sr.stars)))
        await ratings.apply_contributions(
            db, review.content_type, review.object_id, current_user, float(review.stars), new_pairs
        )

    if body.title is not None:
        review.title = body.title
    if body.text is not None:
        review.text = body.text
    review.search_text = await ratings.build_review_search_text(db, review, current_user)

    mention_notify = []
    if body.mentions is not None:
        mention_notify = await sync_review_mentions(db, review, current_user, body.mentions)

    await db.commit()
    await db.refresh(review)
    search_tasks.enqueue_post_sync(review.id)

    if rating_change:
        artist_ids = await ratings.resolve_artist_ids(db, review.content_type, review.object_id)
        enqueue_artist_rating_recompute(artist_ids)
        if review.content_type == "events":
            ev = await db.get(Event, review.object_id)
            if ev and ev.series_id:
                enqueue_series_rating_recompute([ev.series_id])
    for uid in mention_notify:
        enqueue_mention_notification(current_user.id, review.id, uid)
    return await build_review_response(db, review, current_user)


# Delete (tombstone if it has replies, else hard-delete)

async def _take_down(db: AsyncSession, review: Review) -> tuple[set[int], set[int]]:
    """Shared by the delete endpoint and the moderation webhook. Returns affected
    (artist_ids, series_ids) for async roll-up."""
    affected_artists: set[int] = set()
    affected_series: set[int] = set()

    # Reposts are disposable: drop any pointing at this review, and if this row is itself
    # a repost, decrement the original's count.
    if review.repost_of_id is not None:
        # No-op if the original is already gone; the UPDATE just matches no rows.
        await bump_review_counter(db, review.repost_of_id, Review.reposts_count, -1)
    await db.execute(delete(Review).where(Review.repost_of_id == review.id))

    if (review.content_type is not None and review.is_latest
            and not review.is_deleted and review.stars is not None):
        author = await db.get(User, review.user_id)
        pairs = await ratings.subreview_pairs(db, review.id)
        await ratings.retract_contributions(
            db, review.content_type, review.object_id, author, float(review.stars), pairs
        )
        affected_artists = await ratings.resolve_artist_ids(db, review.content_type, review.object_id)
        if review.content_type == "events":
            ev = await db.get(Event, review.object_id)
            if ev and ev.series_id:
                affected_series.add(ev.series_id)
        review.is_latest = False
        # Written before the previous version is promoted: one latest per (user, object) is a
        # unique index (D16), and the flush would otherwise update the older row first.
        await db.flush()
        previous = await db.scalar(
            select(Review).where(
                Review.user_id == review.user_id,
                Review.content_type == review.content_type,
                Review.object_id == review.object_id,
                Review.is_latest.is_(False),
                Review.is_deleted.is_(False),
                Review.id != review.id,
            ).order_by(Review.date_created.desc())
        )
        if previous is not None:
            previous.is_latest = True
            prev_pairs = await ratings.subreview_pairs(db, previous.id)
            await ratings.apply_contributions(
                db, previous.content_type, previous.object_id, author, float(previous.stars), prev_pairs
            )

    # Destroy Cloudinary assets for this review's media.
    media_rows = (await db.execute(select(ReviewMedia).where(ReviewMedia.review_id == review.id))).scalars().all()
    for m in media_rows:
        if m.public_id:
            await s3_media.delete_media(m.public_id)

    rl_id = review.ranked_list_id
    review.ranked_list_id = None
    await db.flush()

    has_children = await db.scalar(select(exists().where(Review.parent_id == review.id)))
    if has_children:
        review.is_deleted = True
        review.title = ""
        review.text = ""
        review.search_text = ""
        await db.execute(delete(ReviewMedia).where(ReviewMedia.review_id == review.id))
        await db.execute(delete(SubReview).where(SubReview.review_id == review.id))
        await db.execute(delete(ReviewArtist).where(ReviewArtist.review_id == review.id))
    else:
        if review.parent_id is not None:
            await bump_review_counter(db, review.parent_id, Review.comments_count, -1)
        await db.delete(review)
        await db.flush()

    if rl_id is not None:
        rl = await db.get(RankedList, rl_id)
        if rl is not None:
            await db.delete(rl)
    return affected_artists, affected_series


async def resync_latest_version(db: AsyncSession, review: Review) -> None:
    """After a review is taken down, its promoted predecessor (if any) goes back into search."""
    if review.content_type is None:
        return
    latest_id = await db.scalar(
        select(Review.id).where(
            Review.user_id == review.user_id, Review.content_type == review.content_type,
            Review.object_id == review.object_id, Review.is_latest.is_(True), Review.is_deleted.is_(False),
        )
    )
    if latest_id is not None:
        search_tasks.enqueue_post_sync(latest_id)


@router.delete("/reviews/{review_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_review(
    review_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete a post/reply/review. Owner only (GDPR self-delete)."""
    review = await db.get(Review, review_id)
    if review is None or review.is_deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    if review.user_id != current_user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your content.")
    artists, series = await _take_down(db, review)
    await db.commit()
    # Deletion, so this one genuinely matters: an un-removed document keeps deleted content
    # searchable. sync_post resolves it to a removal, since is_indexable_post is now false.
    search_tasks.enqueue_post_sync(review.id)
    await resync_latest_version(db, review)
    enqueue_artist_rating_recompute(artists)
    enqueue_series_rating_recompute(series)


# Likes (any Review row)

# Each new like enqueues a notification and a fan-out, so toggling it in a loop is a job pump.
_LIKE_LIMIT = Depends(rate_limit(120, 60, "like"))


@router.post("/reviews/{review_id}/like", status_code=status.HTTP_204_NO_CONTENT,
             dependencies=[_LIKE_LIMIT])
async def like_review(
    review_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    review = await db.get(Review, review_id)
    if review is None or review.is_deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    # A like on a repost pools to the original; the reposter gets a separate notification.
    if review.repost_of_id is not None:
        original = await db.get(Review, review.repost_of_id)
        if original is None or original.is_deleted:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
        reposter_id, repost_id = review.user_id, review.id
    else:
        original, reposter_id, repost_id = review, None, None
    if await is_blocked_either(db, current_user.id, original.user_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't interact with this.")
    res = await db.execute(
        pg_insert(review_likes).values(user_id=current_user.id, review_id=original.id).on_conflict_do_nothing()
    )
    if res.rowcount:
        await bump_review_counter(db, original.id, Review.likes_count, 1)
        await bump_user_affinity(db, current_user.id, original.user_id, settings.AFFINITY_WEIGHT_LIKE)
    await db.commit()
    if res.rowcount:
        if original.user_id != current_user.id:
            enqueue_like_notification(current_user.id, original.id)
        if reposter_id is not None and reposter_id != current_user.id:
            enqueue_like_notification(current_user.id, repost_id)  # "X liked your repost"
        enqueue_affinity_cache_sync(current_user.id)              # top-affinity set may have shifted
        enqueue_fanout_network_like(current_user.id, original.id)  # push to my fans' network-likes


@router.delete("/reviews/{review_id}/like", status_code=status.HTTP_204_NO_CONTENT,
               dependencies=[_LIKE_LIMIT])
async def unlike_review(
    review_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    review = await db.get(Review, review_id)
    if review is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    original = review
    if review.repost_of_id is not None:
        original = await db.get(Review, review.repost_of_id)
        if original is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    res = await db.execute(
        delete(review_likes).where(
            review_likes.c.user_id == current_user.id, review_likes.c.review_id == original.id
        )
    )
    if res.rowcount:
        await bump_review_counter(db, original.id, Review.likes_count, -1)
    await db.commit()


# Reposts (plain pointers; likes/replies pool to the original)

@router.post("/reviews/{review_id}/repost", response_model=ReviewResponse,
             status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(rate_limit(30, 300, "repost"))])
async def repost_review(
    review_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    target = await db.get(Review, review_id)
    if target is None or target.is_deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    # reposting a repost collapses to the underlying original
    original = target if target.repost_of_id is None else await db.get(Review, target.repost_of_id)
    if original is None or original.is_deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    if await is_blocked_either(db, current_user.id, original.user_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't interact with this.")

    existing = await db.scalar(
        select(Review).where(Review.user_id == current_user.id, Review.repost_of_id == original.id)
    )
    if existing is not None:  # idempotent toggle-on
        return await build_review_response(db, existing, current_user)

    repost = Review(
        user_id=current_user.id, repost_of_id=original.id, text="", search_text="",
        popularity_score=hot_score(0, datetime.now(timezone.utc)),
    )
    db.add(repost)
    try:
        await db.flush()
    except IntegrityError as exc:
        # The same repost, a moment earlier (D16's unique index): return that one.
        await db.rollback()
        if "uq_reviews_one_repost" not in str(exc.orig):
            raise
        existing = await db.scalar(
            select(Review).where(Review.user_id == current_user.id, Review.repost_of_id == original.id)
        )
        if existing is None:
            raise
        return await build_review_response(db, existing, current_user)
    await bump_review_counter(db, original.id, Review.reposts_count, 1)
    await bump_user_affinity(db, current_user.id, original.user_id, settings.AFFINITY_WEIGHT_REPOST)
    await db.commit()
    await db.refresh(repost)
    # The response embeds the original as repost_of; the session copy predates the atomic
    # UPDATE and expire_on_commit is off, so it would serialize a stale reposts_count.
    await db.refresh(original)
    if original.user_id != current_user.id:
        enqueue_repost_notification(current_user.id, original.id)
    enqueue_affinity_cache_sync(current_user.id)
    enqueue_fanout_post(repost.id)  # followers see "X reposted" -> circle growth
    return await build_review_response(db, repost, current_user)


@router.delete("/reviews/{review_id}/repost", status_code=status.HTTP_204_NO_CONTENT)
async def unrepost_review(
    review_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remove the current user's repost of this post (id may be the original or a repost of it)."""
    target = await db.get(Review, review_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    original_id = target.repost_of_id or target.id
    repost = await db.scalar(
        select(Review).where(Review.user_id == current_user.id, Review.repost_of_id == original_id)
    )
    if repost is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "You haven't reposted this.")
    await bump_review_counter(db, original_id, Review.reposts_count, -1)
    await db.delete(repost)
    await db.commit()


# Reads (minimal; the feed will drive the rest later)

@router.get("/reviews/{review_id}", response_model=ReviewResponse)
async def get_review(
    review_id: int,
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    review = await db.get(Review, review_id)
    if review is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    await _ensure_not_blocked(db, review, viewer)
    return await build_review_response(db, review, viewer)


async def _ensure_not_blocked(db: AsyncSession, review: Review, viewer: User | None) -> None:
    """A muted author's post still opens when asked for directly; a blocked one doesn't,
    and neither do its replies or earlier versions."""
    if viewer is not None and review.user_id != viewer.id and await is_blocked_either(db, viewer.id, review.user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")


_REPLY_ORDER = {"recent": Review.date_created.desc(), "oldest": Review.date_created.asc()}


@router.get("/reviews/{review_id}/replies", response_model=RepliesResponse)
async def review_replies(
    review_id: int,
    sort: str = Query("top", pattern="^(top|recent|oldest)$"),
    cursor: int = Query(0, ge=0, description="offset from a previous next_cursor"),
    limit: int = Query(20, ge=1, le=50),
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """Replies to a post/review, feed-style. `top` ranks by popularity with the usual boosts
    (followed + top-affinity + premium); each reply also carries the original author's first
    reply to it (inlined). Replies pool to the original if this id is a repost."""
    post = await db.get(Review, review_id)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    target_id = post.repost_of_id or post.id
    target = await db.get(Review, target_id)
    op_author_id = target.user_id if target is not None else None
    await _ensure_not_blocked(db, target or post, viewer)
    base = Review.parent_id == target_id
    if viewer is not None:
        base = and_(base, Review.user_id.not_in(hidden_user_ids_select(viewer.id)))

    if sort == "top":
        cand = (await db.execute(
            select(Review).where(base, Review.is_deleted.is_(False))
            .order_by(Review.popularity_score.desc()).limit(settings.REVIEW_RANK_CANDIDATES)
        )).scalars().all()
        ranked = await rank_reviews(db, cand, viewer.id if viewer else None)
        page = ranked[cursor:cursor + limit]
        next_cursor = cursor + limit if len(ranked) > cursor + limit else None
    else:
        rows = (await db.execute(
            select(Review).where(base, Review.is_deleted.is_(False))
            .order_by(_REPLY_ORDER[sort]).limit(limit + 1).offset(cursor)
        )).scalars().all()
        page = rows[:limit]
        next_cursor = cursor + limit if len(rows) > limit else None

    # the OP's earliest reply to each shown reply (one level deeper), inlined for context
    op_replies: dict[int, Review] = {}
    if page and op_author_id is not None:
        for orr in (await db.execute(
            select(Review).where(
                Review.parent_id.in_([r.id for r in page]),
                Review.user_id == op_author_id, Review.is_deleted.is_(False),
            ).order_by(Review.parent_id, Review.id)
        )).scalars().all():
            op_replies.setdefault(orr.parent_id, orr)

    # Replies and the author's answers to them are built together, then paired back up.
    wanted = list(page) + [op_replies[r.id] for r in page if r.id in op_replies]
    built = {resp.id: resp for resp in await build_review_responses(db, wanted, viewer)}
    items = [
        ReplyItem(reply=built[r.id], op_reply=built[op_replies[r.id].id] if r.id in op_replies else None)
        for r in page
    ]
    return RepliesResponse(items=items, next_cursor=next_cursor)


@router.get("/reviews/{review_id}/versions", response_model=ReviewVersionsResponse)
async def review_versions(
    review_id: int,
    cursor: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=30),
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """Older, superseded versions of this user's review of the same object (newest first).
    Powers the 'see my earlier take' arrow on a review."""
    review = await db.get(Review, review_id)
    if review is None or review.content_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review not found.")
    await _ensure_not_blocked(db, review, viewer)
    rows = (await db.execute(
        select(Review).where(
            Review.user_id == review.user_id,
            Review.content_type == review.content_type,
            Review.object_id == review.object_id,
            Review.id < review.id,
            Review.is_deleted.is_(False),
        ).order_by(Review.id.desc()).limit(limit + 1).offset(cursor)
    )).scalars().all()
    items = await build_review_responses(db, list(rows[:limit]), viewer)
    next_cursor = cursor + limit if len(rows) > limit else None
    return ReviewVersionsResponse(items=items, next_cursor=next_cursor)


@router.get("/reviews/{review_id}/history", response_model=ReviewHistoryResponse)
async def review_history(
    review_id: int,
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """Every live version of this review (older and newer), newest first. Powers swiping
    between a user's takes on one object."""
    review = await db.get(Review, review_id)
    if review is None or review.content_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review not found.")
    await _ensure_not_blocked(db, review, viewer)
    rows = (await db.execute(
        select(Review).where(*_version_conds(review))
        .order_by(Review.id.desc()).limit(settings.REVIEW_HISTORY_MAX)
    )).scalars().all()
    if review not in rows and not review.is_deleted:
        rows.append(review)
    return ReviewHistoryResponse(items=await build_review_responses(db, list(rows), viewer))


@router.get("/objects/{content_type}/{object_id}/my-review", response_model=MyReviewResponse)
async def my_review(
    content_type: str,
    object_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The viewer's current review of an object (null if none) and what they may do next."""
    if content_type not in ratings.REVIEWABLE_TYPES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not a reviewable type.")
    latest = await db.scalar(
        select(Review).where(
            Review.user_id == current_user.id, Review.content_type == content_type,
            Review.object_id == object_id, Review.is_latest.is_(True), Review.is_deleted.is_(False),
        )
    )
    if latest is None:
        return MyReviewResponse(can_review=True, can_rereview=can_rereview(current_user))
    resp = await build_review_response(db, latest, current_user)
    return MyReviewResponse(
        review=resp, versions_count=resp.versions_count,
        can_review=can_rereview(current_user), can_rereview=can_rereview(current_user),
    )


_OBJECT_REVIEW_ORDER = {
    "recent": [Review.date_created.desc()],
    "oldest": [Review.date_created.asc()],
    "highest": [Review.stars.desc(), Review.date_created.desc()],
    "lowest": [Review.stars.asc(), Review.date_created.desc()],
}


@router.get("/objects/{content_type}/{object_id}/reviews", response_model=ObjectReviewsResponse)
async def object_reviews(
    content_type: str,
    object_id: int,
    sort: str = Query("popular", pattern="^(popular|recent|oldest|highest|lowest)$"),
    stars: int | None = Query(None, ge=1, le=5, description="bucket: 1 -> 0.5&1.0, 2 -> 1.5&2.0, ..."),
    following_only: bool = Query(False),
    min_stars: float | None = Query(None, ge=0.5, le=5),
    max_stars: float | None = Query(None, ge=0.5, le=5),
    topic: list[SubReviewTopic] = Query([], max_length=10, description="has a sub-rating on every one of these"),
    topic_min_stars: float | None = Query(None, ge=0.5, le=5, description="each chosen topic rated at least this"),
    topic_max_stars: float | None = Query(None, ge=0.5, le=5, description="each chosen topic rated at most this"),
    written_only: bool = Query(False, description="only reviews with a title or text"),
    cursor: int = Query(0, ge=0, description="offset from a previous next_cursor"),
    limit: int = Query(20, ge=1, le=50),
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """Reviews of a reviewable object. `popular` blends popularity with follow/affinity/premium
    boosts; recent/oldest/highest/lowest are plain orders. Filters: star bucket or range, follows,
    written-only, and topics (the review rated all of them, each within the topic star range)."""
    if content_type not in ratings.REVIEWABLE_TYPES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not a reviewable type.")

    conds = [
        Review.content_type == content_type, Review.object_id == object_id,
        Review.is_latest.is_(True), Review.is_deleted.is_(False), Review.stars.isnot(None),
    ]
    if stars is not None:
        conds.append(Review.stars.in_([stars - 0.5, float(stars)]))
    if min_stars is not None:
        conds.append(Review.stars >= min_stars)
    if max_stars is not None:
        conds.append(Review.stars <= max_stars)
    if written_only:
        conds.append(or_(func.length(func.trim(Review.text)) > 0, func.length(func.trim(Review.title)) > 0))
    for t in dict.fromkeys(topic):
        sub = [SubReview.review_id == Review.id, SubReview.topic == t]
        if topic_min_stars is not None:
            sub.append(SubReview.stars >= topic_min_stars)
        if topic_max_stars is not None:
            sub.append(SubReview.stars <= topic_max_stars)
        conds.append(exists().where(*sub))
    if viewer is not None:
        conds.append(Review.user_id.not_in(hidden_user_ids_select(viewer.id)))
    if following_only:
        if viewer is None:
            return ObjectReviewsResponse(items=[], next_cursor=None)
        conds.append(Review.user_id.in_(
            select(user_follows.c.followed_id).where(user_follows.c.follower_id == viewer.id)
        ))

    if sort == "popular":
        cand = (await db.execute(
            select(Review).where(*conds)
            .order_by(Review.popularity_score.desc()).limit(settings.REVIEW_RANK_CANDIDATES)
        )).scalars().all()
        # make sure followed authors' reviews are in the pool even past the popularity window
        if viewer is not None and not following_only:
            have = {r.id for r in cand}
            extra = (await db.execute(
                select(Review).where(
                    *conds,
                    Review.user_id.in_(
                        select(user_follows.c.followed_id).where(user_follows.c.follower_id == viewer.id)
                    ),
                    Review.id.notin_(have or {-1}),
                )
            )).scalars().all()
            cand += extra
        ranked = await rank_reviews(db, cand, viewer.id if viewer else None)
        page = ranked[cursor:cursor + limit]
        next_cursor = cursor + limit if len(ranked) > cursor + limit else None
    else:
        rows = (await db.execute(
            select(Review).where(*conds)
            .order_by(*_OBJECT_REVIEW_ORDER[sort]).limit(limit + 1).offset(cursor)
        )).scalars().all()
        page = rows[:limit]
        next_cursor = cursor + limit if len(rows) > limit else None

    items = await build_review_responses(db, list(page), viewer)
    return ObjectReviewsResponse(items=items, next_cursor=next_cursor)
