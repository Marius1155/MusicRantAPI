"""Find (and with --execute, fix) the duplicates migration 0087's unique indexes forbid.

    python -m scripts.fix_duplicate_reviews            # report only
    python -m scripts.fix_duplicate_reviews --execute  # fix

Latest reviews: a user with two or more "latest" reviews of one object keeps the newest;
the older ones become superseded versions (like a re-review) and their rating is retracted
from the object's and the user's counts, so it stops counting twice.
Reposts: a user with two reposts of one post keeps the first; the others are removed through
the normal post delete, which also lowers the original's repost count.
"""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import func, select

from app.core.database import async_session_factory
from app.models.social import Review
from app.models.user import User
from app.services import ratings


async def _latest_groups(db):
    return (await db.execute(
        select(Review.user_id, Review.content_type, Review.object_id, func.array_agg(Review.id))
        .where(Review.is_latest.is_(True), Review.is_deleted.is_(False), Review.content_type.is_not(None))
        .group_by(Review.user_id, Review.content_type, Review.object_id)
        .having(func.count() > 1)
    )).all()


async def _repost_groups(db):
    return (await db.execute(
        select(Review.user_id, Review.repost_of_id, func.array_agg(Review.id))
        .where(Review.repost_of_id.is_not(None), Review.is_deleted.is_(False))
        .group_by(Review.user_id, Review.repost_of_id)
        .having(func.count() > 1)
    )).all()


async def run(execute: bool) -> dict:
    from app.api.reviews import _take_down

    async with async_session_factory() as db:
        latest, reposts = await _latest_groups(db), await _repost_groups(db)
        print(f"{len(latest)} user/object pair(s) with more than one latest review")
        print(f"{len(reposts)} user/post pair(s) with more than one repost")
        superseded = removed = 0
        if not execute:
            for uid, ct, oid, ids in latest[:20]:
                print(f"  latest: user {uid} {ct}/{oid} reviews {sorted(ids)}")
            for uid, orig, ids in reposts[:20]:
                print(f"  repost: user {uid} of post {orig}: {sorted(ids)}")
            print("Report only. Run with --execute to fix.")
            return {"latest": len(latest), "reposts": len(reposts)}

        for uid, ct, oid, ids in latest:
            rows = sorted(
                [await db.get(Review, i) for i in ids],
                key=lambda r: (r.date_created, r.id), reverse=True,
            )
            author = await db.get(User, uid)
            for old in rows[1:]:  # keep the newest
                pairs = await ratings.subreview_pairs(db, old.id)
                if old.stars is not None:
                    await ratings.retract_contributions(db, ct, oid, author, float(old.stars), pairs)
                old.is_latest = False
                superseded += 1
        for uid, orig, ids in reposts:
            for rid in sorted(ids)[1:]:  # keep the first
                review = await db.get(Review, rid)
                if review is not None:
                    await _take_down(db, review)
                    removed += 1
        await db.commit()
        print(f"Superseded {superseded} older latest review(s); removed {removed} extra repost(s).")
        return {"superseded": superseded, "removed": removed}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--execute", action="store_true", help="fix instead of only reporting")
    asyncio.run(run(parser.parse_args().execute))


if __name__ == "__main__":
    main()
