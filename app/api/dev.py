"""Local-only debug endpoints (mounted only when ENABLE_DEV_ENDPOINTS=true)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.artist import Artist
from app.services.artist_photo import run_artist_photo_enrichment
from app.utils.swatch import render_artist_photo_report

router = APIRouter(tags=["dev"])


@router.post("/dev/artist-photo/{mbid}")
async def dev_artist_photo(mbid: str, db: AsyncSession = Depends(get_db)):
    """Run the artist-photo enrichment synchronously (no queue, throttle off) for the artist
    with this MusicBrainz id, print the color swatches to the server terminal, and return the
    data as JSON."""
    artist = await db.scalar(select(Artist).where(Artist.musicbrainz_id == mbid))
    if artist is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No artist with that MusicBrainz id")

    result = await run_artist_photo_enrichment(artist.id, throttle=False)
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artist not found")

    print(render_artist_photo_report(artist.name, result))
    return {
        "artist": artist.name,
        "status": result.status,
        "picture": result.picture,
        "apple_artwork_url": result.apple_artwork_url,
        "cloudinary_colors": result.cloudinary_colors,
        "processed_colors": result.processed_colors,
    }
