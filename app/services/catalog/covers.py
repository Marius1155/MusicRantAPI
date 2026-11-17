"""Cover detail: the artwork's own rating + the project it belongs to."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.media import Cover, CoverStatus
from app.models.music import Project, ProjectArtist
from app.schemas.common import ArtistRef, CategoryRatingOut, ProjectRef
from app.schemas.detail import CoverDetailResponse
from app.services.ratings import object_category_ratings


async def get_cover_detail(db: AsyncSession, cover_id: int) -> CoverDetailResponse | None:
    cover = await db.get(Cover, cover_id)
    # Submitted covers are public only once an admin approved them; ids are guessable.
    if cover is None or cover.status != CoverStatus.APPROVED:
        return None
    resp = CoverDetailResponse.model_validate(cover)
    resp.categories = [CategoryRatingOut(**c) for c in await object_category_ratings(db, "covers", cover.id)]
    if cover.content_type == "projects":
        project = await db.get(Project, cover.object_id)
        if project is not None:
            artist_rows = (await db.execute(
                select(Artist.id, Artist.name)
                .join(ProjectArtist, ProjectArtist.artist_id == Artist.id)
                .where(ProjectArtist.project_id == project.id)
                .order_by(ProjectArtist.position)
            )).all()
            resp.project = ProjectRef(
                id=project.id, title=project.title, release_date=project.release_date,
                artists=[ArtistRef(id=i, name=n) for i, n in artist_rows],
            )
    return resp
