#!/usr/bin/env python
"""
Propose merging Dolby Atmos / 360 Reality Audio copies of a song into the normal recording.

MusicBrainz gives every mix its own recording and ISRC. Until 2026-12 the import could pick an
album's Atmos edition, so its songs became second copies of the ones on the singles and other
albums. New imports avoid that (app/imports/musicbrainz/release_selector.py); this finds the
copies already in the catalogue. It asks MusicBrainz's public search which recordings are such
mixes, so it doesn't need the mirror, and writes PENDING rows to song_merge_requests
(approve them in the admin queue). It never merges anything.

A copy needs a normal song by the same primary artist with the same title and a length within
2 seconds, and not a different work.

    python scripts/detect_alternate_mixes.py                       # dry run, everything
    python scripts/detect_alternate_mixes.py --artist "Slayyyter"  # one artist
    python scripts/detect_alternate_mixes.py --execute
    python scripts/detect_alternate_mixes.py --mbids ids.txt       # recording ids from a file
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.core.database import async_session_factory  # noqa: E402
from scripts.detect_song_merges import _canonical, _write  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("alternate_mixes")

SEARCH = "https://musicbrainz.org/ws/2/recording?"
MIXES = ('comment:atmos', 'comment:"360 reality audio"')
PAGE = 100
BATCH = 500

PAIRS = text("""
    WITH alt AS (
        SELECT s.id, s.title, s.length, s.work_mbid, s.isrc, sa.artist_id
          FROM songs s
          JOIN song_artists sa ON sa.song_id = s.id AND sa.position = (
               SELECT min(position) FROM song_artists x WHERE x.song_id = s.id)
         WHERE s.musicbrainz_id = ANY(:batch) AND s.length > 0
    )
    SELECT alt.id AS alt_id, alt.title, alt.length AS alt_length,
           o.id, o.length, o.isrc,
           (SELECT count(*) FROM project_songs ps WHERE ps.song_id = o.id) AS projects
      FROM alt
      JOIN song_artists sb ON sb.artist_id = alt.artist_id
      JOIN songs o ON o.id = sb.song_id
     WHERE o.id <> alt.id
       AND lower(o.title) = lower(alt.title)
       AND o.length > 0 AND abs(o.length - alt.length) <= 2000
       AND NOT o.musicbrainz_id = ANY(:all_alt)
       AND (o.work_mbid IS NULL OR alt.work_mbid IS NULL OR o.work_mbid = alt.work_mbid)
       AND sb.position = (SELECT min(position) FROM song_artists x WHERE x.song_id = o.id)
""")


def _page(query: str, offset: int) -> dict:
    url = SEARCH + urllib.parse.urlencode({"query": query, "fmt": "json", "limit": PAGE, "offset": offset})
    req = urllib.request.Request(url, headers={"User-Agent": "MusicCatalogCheck/1.0"})
    for attempt in range(8):
        time.sleep(1.1 if attempt == 0 else min(60, 5 * 2 ** attempt))  # MusicBrainz: 1 request/s
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError) as exc:
            log.warning("MusicBrainz: %s, retrying", exc)
    raise SystemExit("MusicBrainz kept refusing; try again later.")


def recordings_of_mixes(artist: str | None) -> set[str]:
    out: set[str] = set()
    for mix in MIXES:
        query = mix + (f' AND artist:"{artist}"' if artist else "")
        offset, total = 0, 1
        while offset < total:
            data = _page(query, offset)
            total = data["count"]
            out.update(r["id"] for r in data["recordings"])
            offset += PAGE
        log.info("%s: %s recordings", query, f"{total:,}")
    return out


async def proposals_for(mbids: set[str]) -> list[tuple[dict, dict]]:
    ids = sorted(mbids)
    candidates: dict[int, tuple[dict, list[dict]]] = {}
    async with async_session_factory() as session:
        for i in range(0, len(ids), BATCH):
            for r in (await session.execute(PAIRS, {"batch": ids[i:i + BATCH], "all_alt": ids})).all():
                loser = {"id": r.alt_id, "length": r.alt_length, "title": r.title}
                candidates.setdefault(r.alt_id, (loser, []))[1].append(
                    {"id": r.id, "length": r.length, "isrc": r.isrc, "projects": r.projects})
    return [(_canonical(normal), loser) for loser, normal in candidates.values()]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--artist", help="only this artist's recordings")
    ap.add_argument("--mbids", help="file with one recording MBID per line, instead of searching")
    ap.add_argument("--execute", action="store_true", help="write PENDING rows (default: report)")
    args = ap.parse_args()

    if args.mbids:
        with open(args.mbids) as f:
            mbids = {line.strip() for line in f if line.strip()}
    else:
        mbids = recordings_of_mixes(args.artist)
    pairs = await proposals_for(mbids)
    log.info("%s mixes on MusicBrainz, %s of ours have a normal copy", f"{len(mbids):,}", f"{len(pairs):,}")
    if not args.execute:
        for winner, loser in pairs[:30]:
            log.info("  would merge %s: song %s -> %s", loser["title"], loser["id"], winner["id"])
        log.info("DRY RUN - nothing written. Re-run with --execute.")
        return
    written, skipped = await _write(pairs, "another mix (Dolby Atmos / 360) of the same song")
    log.info("queued %s proposal(s), skipped %s already proposed/decided", f"{written:,}", f"{skipped:,}")


if __name__ == "__main__":
    asyncio.run(main())
