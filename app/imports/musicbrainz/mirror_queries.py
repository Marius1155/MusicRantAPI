"""Read-only, set-based SQL against the MusicBrainz mirror (filtering lives in derive.py)."""
from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import datetime

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.imports.musicbrainz.constants import (
    ALLOWED_PRIMARY_TYPE_IDS,
    MB_STATUS_OFFICIAL,
    VARIOUS_ARTISTS_GID,
    VIDEO_MEDIUM_FORMAT_NAMES,
)

_ALLOWED_TYPE_IDS = sorted(ALLOWED_PRIMARY_TYPE_IDS)
_VIDEO_FORMATS = sorted(VIDEO_MEDIUM_FORMAT_NAMES)

# Drops the Various Artists compilations. Expects `rg` in scope and a :va_gid param.
_NOT_VARIOUS_ARTISTS = """
        AND NOT EXISTS (
            SELECT 1 FROM artist_credit_name acn
            JOIN artist a ON a.id = acn.artist
            WHERE acn.artist_credit = rg.artist_credit AND a.gid = CAST(:va_gid AS uuid)
        )"""


async def _rows(
    session: AsyncSession,
    sql: str,
    *,
    expanding: Sequence[str] = (),
    **params,
) -> list[dict]:
    stmt = text(sql)
    for name in expanding:
        stmt = stmt.bindparams(bindparam(name, expanding=True))
    result = await session.execute(stmt, params)
    return [dict(m) for m in result.mappings().all()]


# Release groups

async def fetch_release_groups(session: AsyncSession, rg_mbids: list[str]) -> list[dict]:
    """id, gid, name, artist_credit, primary_type (name) for allowed-type RGs only.

    The derivation choke point: anything filtered out here is never imported, whichever
    path (full import or incremental refresh) supplied the gids.
    """
    if not rg_mbids:
        return []
    return await _rows(
        session,
        f"""
        SELECT rg.id, rg.gid::text AS gid, rg.name, rg.artist_credit, pt.name AS primary_type
        FROM release_group rg
        JOIN release_group_primary_type pt ON pt.id = rg.type
        WHERE rg.gid = ANY(CAST(:rg_mbids AS uuid[])) AND rg.type IN :type_ids{_NOT_VARIOUS_ARTISTS}
        """,
        expanding=["type_ids"],
        rg_mbids=list(rg_mbids),
        type_ids=_ALLOWED_TYPE_IDS,
        va_gid=VARIOUS_ARTISTS_GID,
    )


async def fetch_release_group_secondary_types(
    session: AsyncSession, rg_ids: list[int]
) -> list[dict]:
    """release_group id -> one row per secondary type name ("Compilation", "Live", ...).

    Orthogonal to the primary type: these are what separate a greatest-hits package or a
    soundtrack from an artist's actual albums.
    """
    if not rg_ids:
        return []
    return await _rows(
        session,
        """
        SELECT j.release_group AS rg_id, st.name
        FROM release_group_secondary_type_join j
        JOIN release_group_secondary_type st ON st.id = j.secondary_type
        WHERE j.release_group IN :rg_ids
        """,
        expanding=["rg_ids"],
        rg_ids=rg_ids,
    )


async def fetch_release_groups_by_barcode(
    session: AsyncSession, barcodes: list[str]
) -> list[dict]:
    """barcode -> its release_group gid + name (for testing covers/colors by UPC)."""
    if not barcodes:
        return []
    return await _rows(
        session,
        """
        SELECT r.barcode, r.gid::text AS release_gid,
               rg.gid::text AS rg_gid, rg.name AS rg_name
        FROM release r
        JOIN release_group rg ON rg.id = r.release_group
        WHERE r.barcode IN :barcodes
        ORDER BY r.barcode, r.id
        """,
        expanding=["barcodes"],
        barcodes=barcodes,
    )


async def count_release_groups(session: AsyncSession) -> int:
    """Total importable release groups in the mirror."""
    rows = await _rows(
        session,
        f"""
        SELECT count(*) AS n FROM release_group rg
        WHERE rg.type IN :type_ids{_NOT_VARIOUS_ARTISTS}
        """,
        expanding=["type_ids"],
        type_ids=_ALLOWED_TYPE_IDS,
        va_gid=VARIOUS_ARTISTS_GID,
    )
    return rows[0]["n"]


async def fetch_rg_id_page(
    session: AsyncSession, after: int, limit: int, shards: int = 1, shard: int = 0
) -> list[dict]:
    """One keyset page of importable release groups: [{id, gid}], ordered by id.

    With shards > 1, returns only rows where id % shards == shard, so independent
    processes can split the work with no overlap.
    """
    shard_clause = " AND rg.id % :shards = :shard" if shards > 1 else ""
    params: dict = {
        "type_ids": _ALLOWED_TYPE_IDS,
        "after": after,
        "lim": limit,
        "va_gid": VARIOUS_ARTISTS_GID,
    }
    if shards > 1:
        params["shards"] = shards
        params["shard"] = shard
    return await _rows(
        session,
        f"""
        SELECT rg.id, rg.gid::text AS gid
        FROM release_group rg
        WHERE rg.type IN :type_ids AND rg.id > :after{shard_clause}{_NOT_VARIOUS_ARTISTS}
        ORDER BY rg.id
        LIMIT :lim
        """,
        expanding=["type_ids"],
        **params,
    )


async def iter_release_group_mbids(
    session: AsyncSession, batch_size: int, start_after: int = 0
) -> AsyncIterator[list[str]]:
    """Keyset-paginate allowed-type release group MBIDs, yielding batches of gids."""
    after = start_after
    while True:
        rows = await fetch_rg_id_page(session, after, batch_size)
        if not rows:
            return
        after = rows[-1]["id"]
        yield [r["gid"] for r in rows]


async def fetch_rg_first_release_dates(session: AsyncSession, rg_ids: list[int]) -> list[dict]:
    """id, year, month, day from release_group_meta."""
    if not rg_ids:
        return []
    return await _rows(
        session,
        """
        SELECT id,
               first_release_date_year  AS year,
               first_release_date_month AS month,
               first_release_date_day   AS day
        FROM release_group_meta
        WHERE id IN :rg_ids
        """,
        expanding=["rg_ids"],
        rg_ids=rg_ids,
    )


# Releases / media / tracks

async def fetch_official_releases(session: AsyncSession, rg_ids: list[int]) -> list[dict]:
    """id, gid, release_group, artist_credit, barcode, comment for Official releases."""
    if not rg_ids:
        return []
    return await _rows(
        session,
        """
        SELECT r.id, r.gid::text AS gid, r.release_group, r.artist_credit, r.barcode, r.comment
        FROM release r
        WHERE r.release_group IN :rg_ids AND r.status = :official
        """,
        expanding=["rg_ids"],
        rg_ids=rg_ids,
        official=MB_STATUS_OFFICIAL,
    )


async def fetch_release_dates(session: AsyncSession, release_ids: list[int]) -> list[dict]:
    """release, year, month, day across both country tables (caller picks earliest)."""
    if not release_ids:
        return []
    return await _rows(
        session,
        """
        SELECT release, date_year AS year, date_month AS month, date_day AS day
        FROM release_country WHERE release IN :release_ids
        UNION ALL
        SELECT release, date_year AS year, date_month AS month, date_day AS day
        FROM release_unknown_country WHERE release IN :release_ids
        """,
        expanding=["release_ids"],
        release_ids=release_ids,
    )


async def fetch_media(session: AsyncSession, release_ids: list[int]) -> list[dict]:
    """id, release, position, track_count, format (name) - caller drops video formats."""
    if not release_ids:
        return []
    return await _rows(
        session,
        """
        SELECT m.id, m.release, m.position, m.track_count, mf.name AS format
        FROM medium m
        LEFT JOIN medium_format mf ON mf.id = m.format
        WHERE m.release IN :release_ids
        """,
        expanding=["release_ids"],
        release_ids=release_ids,
    )


async def fetch_release_expected_tracks(
    session: AsyncSession, release_gids: list[str]
) -> dict[str, int]:
    """release gid -> declared tracklist length (sum of track_count over non-video media)."""
    if not release_gids:
        return {}
    rows = await _rows(
        session,
        """
        SELECT r.gid::text AS gid, COALESCE(SUM(m.track_count), 0) AS expected
        FROM release r
        JOIN medium m ON m.release = r.id
        LEFT JOIN medium_format mf ON mf.id = m.format
        WHERE r.gid = ANY(CAST(:gids AS uuid[]))
          AND (mf.name IS NULL OR mf.name NOT IN :video_formats)
        GROUP BY r.gid
        """,
        expanding=["video_formats"],
        gids=list(release_gids),
        video_formats=_VIDEO_FORMATS,
    )
    return {r["gid"]: int(r["expected"]) for r in rows}


async def fetch_tracks(session: AsyncSession, medium_ids: list[int]) -> list[dict]:
    """Tracks joined to their recording (the audio work)."""
    if not medium_ids:
        return []
    return await _rows(
        session,
        """
        SELECT t.medium, t.recording, t.position, t.is_data_track,
               t.name   AS track_name,
               t.length AS track_length,
               rec.gid::text    AS rec_gid,
               rec.name         AS rec_name,
               rec.length       AS rec_length,
               rec.artist_credit AS rec_artist_credit,
               rec.comment      AS rec_comment,
               rec.video        AS rec_video
        FROM track t
        JOIN recording rec ON rec.id = t.recording
        WHERE t.medium IN :medium_ids
        """,
        expanding=["medium_ids"],
        medium_ids=medium_ids,
    )


async def fetch_isrcs(session: AsyncSession, recording_ids: list[int]) -> list[dict]:
    """recording, isrc - ordered so the first per recording is stable."""
    if not recording_ids:
        return []
    return await _rows(
        session,
        """
        SELECT recording, isrc
        FROM isrc
        WHERE recording IN :recording_ids
        ORDER BY recording, id
        """,
        expanding=["recording_ids"],
        recording_ids=recording_ids,
    )


# Artists / credits

async def fetch_credit_artists(session: AsyncSession, credit_ids: list[int]) -> list[dict]:
    """Ordered artists per artist_credit, with the artist detail we derive from."""
    if not credit_ids:
        return []
    return await _rows(
        session,
        """
        SELECT acn.artist_credit, acn.position, acn.artist AS artist_id,
               a.gid::text AS gid, a.name,
               a.begin_date_year  AS begin_year,
               a.begin_date_month AS begin_month,
               a.begin_date_day   AS begin_day,
               at.name AS artist_type,
               g.name  AS gender,
               ar.name AS area_name
        FROM artist_credit_name acn
        JOIN artist a ON a.id = acn.artist
        LEFT JOIN artist_type at ON at.id = a.type
        LEFT JOIN gender g ON g.id = a.gender
        LEFT JOIN area ar ON ar.id = a.area
        WHERE acn.artist_credit IN :credit_ids
        ORDER BY acn.artist_credit, acn.position
        """,
        expanding=["credit_ids"],
        credit_ids=credit_ids,
    )


async def fetch_artists_by_mbid(session: AsyncSession, artist_mbids: list[str]) -> list[dict]:
    """Artist detail by MBID - for artist-only incremental re-derivation."""
    if not artist_mbids:
        return []
    return await _rows(
        session,
        """
        SELECT a.id AS artist_id, a.gid::text AS gid, a.name,
               a.begin_date_year  AS begin_year,
               a.begin_date_month AS begin_month,
               a.begin_date_day   AS begin_day,
               at.name AS artist_type,
               g.name  AS gender,
               ar.name AS area_name
        FROM artist a
        LEFT JOIN artist_type at ON at.id = a.type
        LEFT JOIN gender g ON g.id = a.gender
        LEFT JOIN area ar ON ar.id = a.area
        WHERE a.gid = ANY(CAST(:mbids AS uuid[]))
        """,
        mbids=list(artist_mbids),
    )


# Labels

async def fetch_labels(session: AsyncSession, release_ids: list[int]) -> list[dict]:
    """release, label_name, label_mbid - ordered so the first per release is stable.

    The gid comes back too because our labels table is keyed on it: identity has to survive
    a rename, otherwise a renamed label looks new and drags its whole catalogue into the
    next re-derive.
    """
    if not release_ids:
        return []
    return await _rows(
        session,
        """
        SELECT rl.release, l.name AS label_name, l.gid::text AS label_mbid
        FROM release_label rl
        JOIN label l ON l.id = rl.label
        WHERE rl.release IN :release_ids
        ORDER BY rl.release, rl.id
        """,
        expanding=["release_ids"],
        release_ids=release_ids,
    )


# Tags / genres

async def fetch_genre_names(session: AsyncSession) -> set[str]:
    """Lowercased set of curated genre names - used to filter the free-text tags."""
    rows = await _rows(session, "SELECT name FROM genre")
    return {r["name"].lower() for r in rows if r["name"]}


async def _fetch_tags(
    session: AsyncSession, table: str, entity_col: str, ids: list[int]
) -> list[dict]:
    if not ids:
        return []
    return await _rows(
        session,
        f"""
        SELECT tt.{entity_col} AS entity_id, t.name AS tag_name, tt.count AS count
        FROM {table} tt
        JOIN tag t ON t.id = tt.tag
        WHERE tt.{entity_col} IN :ids
        """,
        expanding=["ids"],
        ids=ids,
    )


async def fetch_release_group_tags(session: AsyncSession, rg_ids: list[int]) -> list[dict]:
    return await _fetch_tags(session, "release_group_tag", "release_group", rg_ids)


async def fetch_recording_tags(session: AsyncSession, recording_ids: list[int]) -> list[dict]:
    return await _fetch_tags(session, "recording_tag", "recording", recording_ids)


async def fetch_artist_tags(session: AsyncSession, artist_ids: list[int]) -> list[dict]:
    return await _fetch_tags(session, "artist_tag", "artist", artist_ids)


# URL relationships (streaming + social links)

async def _fetch_url_links(
    session: AsyncSession, table: str, entity_ids: list[int]
) -> list[dict]:
    if not entity_ids:
        return []
    return await _rows(
        session,
        f"""
        SELECT lu.entity0 AS entity_id, u.url AS url, lt.name AS link_type
        FROM {table} lu
        JOIN url u ON u.id = lu.entity1
        JOIN link lk ON lk.id = lu.link
        JOIN link_type lt ON lt.id = lk.link_type
        WHERE lu.entity0 IN :ids
        ORDER BY lu.entity0, lu.id
        """,
        expanding=["ids"],
        ids=entity_ids,
    )


async def fetch_recording_works(
    session: AsyncSession, recording_ids: list[int]
) -> list[dict]:
    """The work each recording is *of*, for recordings linked to exactly one.

    Search dedupes songs on the work, because title + artist cannot tell "the same song
    again" from "a different song with the same name" - Madonna has twelve recordings of
    the work "Vogue" but two distinct works both called "Forbidden Love".

    Recordings linked to several works are skipped: a medley is a recording of all of them
    and no single one identifies it, so picking one would fold the medley into whichever it
    picked. Those keep a null work and fall back to the title.
    """
    if not recording_ids:
        return []
    return await _rows(
        session,
        """
        SELECT lrw.entity0 AS entity_id, max(w.gid::text) AS work_mbid
        FROM l_recording_work lrw
        JOIN work w ON w.id = lrw.entity1
        WHERE lrw.entity0 IN :ids
        GROUP BY lrw.entity0
        HAVING count(DISTINCT lrw.entity1) = 1
        """,
        expanding=["ids"],
        ids=recording_ids,
    )


async def fetch_release_url_links(session: AsyncSession, release_ids: list[int]) -> list[dict]:
    return await _fetch_url_links(session, "l_release_url", release_ids)


async def fetch_recording_url_links(session: AsyncSession, recording_ids: list[int]) -> list[dict]:
    return await _fetch_url_links(session, "l_recording_url", recording_ids)


async def fetch_release_group_url_links(session: AsyncSession, rg_ids: list[int]) -> list[dict]:
    return await _fetch_url_links(session, "l_release_group_url", rg_ids)


async def fetch_artist_url_links(session: AsyncSession, artist_ids: list[int]) -> list[dict]:
    return await _fetch_url_links(session, "l_artist_url", artist_ids)


# Incremental change detection (dump-based sync)
#
# Map every kept table that carries last_updated back to the release group / artist whose
# derived data depends on it, so a refresh re-derives only what changed since `since`.
# (Tables without last_updated - isrc, release_country, release_group_meta, artist_credit* -
# are caught via the release/recording rows that reference them.)

async def fetch_changed_release_group_mbids(session: AsyncSession, since: datetime) -> set[str]:
    """Release group gids whose derived data may have changed since `since`.

    There is deliberately no `label` branch. A label's own attributes changing used to drag
    every album on that label in for a full re-derive - measured at 538,969 of 1,088,374
    release groups on the 2026-09-07 run, half the work, to update one cached string.
    Labels are their own entity now: fetch_changed_label_mbids finds them, derive_labels
    updates the row, and incremental.refresh_label_name propagates a rename to the affected
    projects with one indexed UPDATE.

    `release_label` stays, because that is the *association* changing - this album is now on
    a different label - which genuinely does change the album's derived data.
    """
    rows = await _rows(
        session,
        """
        SELECT DISTINCT gid FROM (
            SELECT rg.gid::text AS gid
            FROM release_group rg WHERE rg.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM release r JOIN release_group rg ON rg.id = r.release_group
            WHERE r.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM recording rec
            JOIN track t   ON t.recording = rec.id
            JOIN medium m  ON m.id = t.medium
            JOIN release r ON r.id = m.release
            JOIN release_group rg ON rg.id = r.release_group
            WHERE rec.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM track t
            JOIN medium m  ON m.id = t.medium
            JOIN release r ON r.id = m.release
            JOIN release_group rg ON rg.id = r.release_group
            WHERE t.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM medium m
            JOIN release r ON r.id = m.release
            JOIN release_group rg ON rg.id = r.release_group
            WHERE m.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM release_group_tag rgt JOIN release_group rg ON rg.id = rgt.release_group
            WHERE rgt.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM recording_tag rt
            JOIN track t   ON t.recording = rt.recording
            JOIN medium m  ON m.id = t.medium
            JOIN release r ON r.id = m.release
            JOIN release_group rg ON rg.id = r.release_group
            WHERE rt.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM release_label rl
            JOIN release r ON r.id = rl.release
            JOIN release_group rg ON rg.id = r.release_group
            WHERE rl.last_updated > :since


            UNION
            SELECT rg.gid::text
            FROM l_release_url lu
            JOIN release r ON r.id = lu.entity0
            JOIN release_group rg ON rg.id = r.release_group
            WHERE lu.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM l_release_group_url lu
            JOIN release_group rg ON rg.id = lu.entity0
            WHERE lu.last_updated > :since

            UNION
            SELECT rg.gid::text
            FROM l_recording_url lu
            JOIN recording rec ON rec.id = lu.entity0
            JOIN track t   ON t.recording = rec.id
            JOIN medium m  ON m.id = t.medium
            JOIN release r ON r.id = m.release
            JOIN release_group rg ON rg.id = r.release_group
            WHERE lu.last_updated > :since
        ) s
        """,
        since=since,
    )
    return {r["gid"] for r in rows}


async def fetch_changed_label_mbids(session: AsyncSession, since: datetime) -> set[str]:
    """Label gids whose own attributes changed since `since`.

    Cheap by design: one indexed scan of a 348k-row table, and each hit costs a single row
    update on our side rather than re-deriving that label's whole catalogue.
    """
    rows = await _rows(
        session,
        "SELECT l.gid::text AS gid FROM label l WHERE l.last_updated > :since",
        since=since,
    )
    return {r["gid"] for r in rows}


async def fetch_labels_by_mbid(session: AsyncSession, mbids: list[str]) -> list[dict]:
    """gid + name for a set of labels. uuid to uuid, never gid::text = ANY(...) - casting
    defeats the gid index (measured 32.6s vs 1.2s on recordings)."""
    if not mbids:
        return []
    return await _rows(
        session,
        "SELECT l.gid::text AS gid, l.name FROM label l "
        "WHERE l.gid = ANY(CAST(:mbids AS uuid[]))",
        mbids=mbids,
    )


async def fetch_changed_artist_mbids(session: AsyncSession, since: datetime) -> set[str]:
    """Artist gids whose own attributes/tags/links changed since `since`."""
    rows = await _rows(
        session,
        """
        SELECT DISTINCT gid FROM (
            SELECT a.gid::text AS gid FROM artist a WHERE a.last_updated > :since
            UNION
            SELECT a.gid::text FROM artist_tag at JOIN artist a ON a.id = at.artist
            WHERE at.last_updated > :since
            UNION
            SELECT a.gid::text FROM l_artist_url lu JOIN artist a ON a.id = lu.entity0
            WHERE lu.last_updated > :since
        ) s
        """,
        since=since,
    )
    return {r["gid"] for r in rows}


async def fetch_max_last_updated(session: AsyncSession) -> datetime | None:
    """Newest last_updated across the core tables - the dump's effective freshness (= new high-water-mark)."""
    rows = await _rows(
        session,
        """
        SELECT max(m) AS t FROM (
            SELECT max(last_updated) AS m FROM release_group
            UNION ALL SELECT max(last_updated) FROM release
            UNION ALL SELECT max(last_updated) FROM recording
            UNION ALL SELECT max(last_updated) FROM track
            UNION ALL SELECT max(last_updated) FROM artist
        ) s
        """,
    )
    return rows[0]["t"] if rows else None


async def fetch_mirror_fingerprint(session: AsyncSession) -> dict[str, int]:
    """Row counts for the core tables, used to spot a half-loaded mirror.

    Stage A is a truncate-and-reload, so a sync started at the wrong moment would derive
    from a partial mirror and read missing rows as deletions. The next run compares these
    counts against the last completed one; a sharp drop means the load never finished.

    Uses the planner's row estimate, not count(*) - exact counts across five tables of tens
    of millions of rows would take minutes on the mirror instance for a sanity check that
    only needs the right order of magnitude.
    """
    rows = await _rows(
        session,
        """
        SELECT relname AS t, GREATEST(reltuples, 0)::bigint AS n
        FROM pg_class c JOIN pg_namespace ns ON ns.oid = c.relnamespace
        WHERE relname IN ('release_group','release','recording','track','artist')
          AND ns.nspname = current_schema()
        """,
    )
    return {r["t"]: int(r["n"]) for r in rows}


async def fetch_release_group_redirects(
    session: AsyncSession, gids: Sequence[str]
) -> dict[str, str]:
    """old release-group gid -> the gid it was merged into, for the given *new* gids.

    MusicBrainz keeps a redirect row when it merges two entities. Without following them a
    merged album duplicates instead of updating: the dead gid is gone from the mirror, so
    change detection can never return it, while the winner matches none of our rows and gets
    inserted as a second album - stranding any reviews on the frozen original.
    """
    if not gids:
        return {}
    rows = await _rows(
        session,
        """
        SELECT r.gid::text AS old_gid, rg.gid::text AS new_gid
        FROM release_group_gid_redirect r
        JOIN release_group rg ON rg.id = r.new_id
        WHERE rg.gid = ANY(CAST(:gids AS uuid[]))
        """,
        gids=list(gids),
    )
    return {r["old_gid"]: r["new_gid"] for r in rows}


async def fetch_recording_redirects(
    session: AsyncSession, gids: Sequence[str]
) -> dict[str, str]:
    """old recording gid -> the gid it was merged into. Same problem as release groups,
    on the far larger recording table (4.93M redirects)."""
    if not gids:
        return {}
    rows = await _rows(
        session,
        """
        SELECT r.gid::text AS old_gid, rec.gid::text AS new_gid
        FROM recording_gid_redirect r
        JOIN recording rec ON rec.id = r.new_id
        WHERE rec.gid = ANY(CAST(:gids AS uuid[]))
        """,
        gids=list(gids),
    )
    return {r["old_gid"]: r["new_gid"] for r in rows}
