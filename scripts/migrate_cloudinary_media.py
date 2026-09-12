"""Move everything still on Cloudinary onto S3, so the account can be closed.

Three kinds of asset, one primitive. Album covers come back from Cover Art Archive and artist
photos from the Apple artwork URL we already stored, because re-fetching the upstream master
beats copying Cloudinary's re-encode of it. User uploads have no upstream, so their bytes are
copied out of Cloudinary before the account goes away.

Idempotent: rows already pointing at the CDN are skipped, so a re-run only picks up what
failed. Dry run unless --execute.

    python scripts/migrate_cloudinary_media.py --what all
    python scripts/migrate_cloudinary_media.py --what uploads --execute
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import async_session_factory  # noqa: E402
from app.integrations import s3_media  # noqa: E402
from app.services import media_uploads  # noqa: E402
from app.utils.colors import COLOR_FIELDS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("migrate")

CAA_URL = "https://coverartarchive.org/release-group/{mbid}/front-{size}"


class Target:
    """One row to move: where its bytes come from, and where the result is written back."""

    def __init__(self, label, source_url, role, prefix, table, pk, url_column,
                 color_prefix=None, public_id_column=None):
        self.label = label
        self.source_url = source_url
        self.role = role
        self.prefix = prefix
        self.table = table
        self.pk = pk
        self.url_column = url_column
        self.color_prefix = color_prefix
        self.public_id_column = public_id_column


async def _collect(session, what: str) -> list[Target]:
    targets: list[Target] = []
    q = lambda sql: session.execute(text(sql))  # noqa: E731

    if what in ("all", "covers"):
        rows = (await q("""
            select c.id, p.release_group_mbid
            from covers c join projects p on p.id = c.object_id
            where c.image like '%cloudinary%' and c.public_id is null
              and c.content_type = 'projects' and p.release_group_mbid is not null
        """)).all()
        for r in rows:
            targets.append(Target(
                f"cover {r.id}", CAA_URL.format(mbid=r.release_group_mbid, size=settings.CAA_FRONT_SIZE),
                "cover", s3_media.cover_prefix(r.release_group_mbid), "covers", r.id, "image", ""))

    if what in ("all", "artists"):
        rows = (await q("""
            select id, apple_artwork_src from artists
            where picture like '%cloudinary%' and apple_artwork_src is not null and apple_artwork_src <> ''
        """)).all()
        for r in rows:
            targets.append(Target(
                f"artist {r.id}", r.apple_artwork_src, "artist",
                s3_media.artist_prefix(r.id), "artists", r.id, "picture", ""))

    if what in ("all", "uploads"):
        # No upstream for these: the bytes only exist on Cloudinary.
        for column, role, prefix_fn, colors in [
            ("profile_picture", "avatar", s3_media.avatar_prefix, "profile_picture_"),
            ("banner_picture", "banner", s3_media.banner_prefix, "banner_picture_"),
        ]:
            rows = (await q(f"select id, {column} as url from users where {column} like '%cloudinary%'")).all()
            for r in rows:
                targets.append(Target(f"user {r.id} {column}", r.url, role, prefix_fn(r.id),
                                      "users", r.id, column, colors))

        rows = (await q("select id, image from covers where image like '%cloudinary%' and public_id is not null")).all()
        for r in rows:
            targets.append(Target(f"submitted cover {r.id}", r.image, "cover",
                                  f"covers/submitted/migrated_{r.id}", "covers", r.id, "image", "",
                                  public_id_column="public_id"))

        rows = (await q("select id, media_url, conversation_id from messages where media_url like '%cloudinary%'")).all()
        for r in rows:
            targets.append(Target(f"message {r.id}", r.media_url, "dm",
                                  s3_media.dm_prefix(r.conversation_id, f"migrated_{r.id}"),
                                  "messages", r.id, "media_url", public_id_column="public_id"))

        rows = (await q("select id, picture from conversations where picture like '%cloudinary%'")).all()
        for r in rows:
            targets.append(Target(f"conversation {r.id}", r.picture, "avatar",
                                  s3_media.conversation_prefix(r.id), "conversations", r.id, "picture", ""))

        for table, entity in [("events", "event"), ("event_series", "series")]:
            rows = (await q(f"select id, picture from {table} where picture like '%cloudinary%'")).all()
            for r in rows:
                targets.append(Target(f"{entity} {r.id}", r.picture, "event",
                                      s3_media.event_prefix(entity, r.id), table, r.id, "picture", ""))

    return targets


def _is_video(url: str) -> bool:
    return "/video/upload/" in url or url.endswith(".mp4")


async def _move_video(target: Target) -> str:
    """Video has no image pipeline: pull the file out of Cloudinary, drop it in the quarantine
    bucket, and let MediaConvert produce the renditions the same way a fresh upload would."""
    import httpx

    from app.integrations import mediaconvert

    async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
        response = await client.get(target.source_url)
    if response.status_code == 404:
        return "source gone"
    if not response.is_success:
        return f"retryable: HTTP {response.status_code}"

    token = target.prefix.rsplit("/", 1)[-1]
    key = s3_media.upload_key(0, token)
    await s3_media._put(settings.S3_UPLOADS_BUCKET, key, response.content, "video/mp4", None)

    try:
        job_id = await mediaconvert.submit(key, f"{target.prefix}/v1",
                                           float(settings.MESSAGE_VIDEO_MAX_SECONDS))
    except mediaconvert.MediaConvertError as exc:
        return f"retryable: {exc}"

    # Point the row at the prefix now so the finaliser can find it when the job lands.
    async with async_session_factory() as session:
        async with session.begin():
            await session.execute(
                text(f"update {target.table} set {target.public_id_column} = :pid where id = :pk"),
                {"pid": target.prefix, "pk": target.pk})

    from app.workers import video_tasks
    video_tasks.enqueue_finalize(job_id, target.prefix, 1, 0)
    return "transcoding"


async def _move(target: Target, execute: bool) -> str:
    if not execute:
        return "dry-run"
    if _is_video(target.source_url):
        return await _move_video(target)
    try:
        result = await media_uploads.ingest_remote(
            role=target.role, prefix=target.prefix,
            source_url=target.source_url, current_url=None,
        )
    except media_uploads.RemoteFetchError as exc:
        return f"retryable: {exc}"
    if result is None:
        return "source gone"

    sets = [f"{target.url_column} = :url"]
    params = {"url": result.url, "pk": target.pk}
    if target.color_prefix is not None:
        for field in COLOR_FIELDS:
            sets.append(f"{target.color_prefix}{field} = :{field}")
            params[field] = result.colors[field]
    if target.public_id_column:
        sets.append(f"{target.public_id_column} = :pid")
        params["pid"] = target.prefix

    async with async_session_factory() as session:
        async with session.begin():
            await session.execute(
                text(f"update {target.table} set {', '.join(sets)} where id = :pk"), params)
    return "moved"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--what", choices=["all", "covers", "artists", "uploads"], default="all")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0, help="stop after N (for a smoke run)")
    args = parser.parse_args()

    if not s3_media.configured():
        sys.exit("media storage is not configured; check S3_MEDIA_BUCKET and MEDIA_CDN_DOMAIN")

    async with async_session_factory() as session:
        targets = await _collect(session, args.what)
    if args.limit:
        targets = targets[: args.limit]
    logger.info("%d assets to move%s", len(targets), "" if args.execute else " (dry run)")

    counts: dict[str, int] = {}
    semaphore = asyncio.Semaphore(args.concurrency)
    done = 0

    async def run(target: Target) -> None:
        nonlocal done
        async with semaphore:
            outcome = await _move(target, args.execute)
        counts[outcome.split(":")[0]] = counts.get(outcome.split(":")[0], 0) + 1
        done += 1
        if outcome not in ("moved", "dry-run"):
            logger.warning("%s: %s", target.label, outcome)
        if done % 50 == 0:
            logger.info("%d/%d", done, len(targets))

    await asyncio.gather(*(run(t) for t in targets))
    logger.info("done: %s", counts)


if __name__ == "__main__":
    asyncio.run(main())
