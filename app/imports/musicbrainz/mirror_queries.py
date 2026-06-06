"""Read-only, set-based SQL against the MusicBrainz mirror (filtering lives in derive.py)."""
from __future__ import annotations

from collections.abc import AsyncIterator, Sequence

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.imports.musicbrainz.constants import ALLOWED_PRIMARY_TYPE_IDS, MB_STATUS_OFFICIAL

_ALLOWED_TYPE_IDS = sorted(ALLOWED_PRIMARY_TYPE_IDS)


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
    """id, gid, name, artist_credit, primary_type (name) for allowed-type RGs only."""
    if not rg_mbids:
        return []
    return await _rows(
        session,
        """
        SELECT rg.id, rg.gid::text AS gid, rg.name, rg.artist_credit, pt.name AS primary_type
        FROM release_group rg
        JOIN release_group_primary_type pt ON pt.id = rg.type
        WHERE rg.gid::text IN :rg_mbids AND rg.type IN :type_ids
        """,
        expanding=["rg_mbids", "type_ids"],
        rg_mbids=rg_mbids,
        type_ids=_ALLOWED_TYPE_IDS,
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
    """Total allowed-type release groups in the mirror."""
    rows = await _rows(
        session,
        "SELECT count(*) AS n FROM release_group WHERE type IN :type_ids",
        expanding=["type_ids"],
        type_ids=_ALLOWED_TYPE_IDS,
    )
    return rows[0]["n"]


async def fetch_rg_id_page(
    session: AsyncSession, after: int, limit: int, shards: int = 1, shard: int = 0
) -> list[dict]:
    """One keyset page of allowed-type release groups: [{id, gid}], ordered by id.

    With shards > 1, returns only rows where id % shards == shard, so independent
    processes can split the work with no overlap.
    """
    shard_clause = " AND rg.id % :shards = :shard" if shards > 1 else ""
    params: dict = {"type_ids": _ALLOWED_TYPE_IDS, "after": after, "lim": limit}
    if shards > 1:
        params["shards"] = shards
        params["shard"] = shard
    return await _rows(
        session,
        f"""
        SELECT rg.id, rg.gid::text AS gid
        FROM release_group rg
        WHERE rg.type IN :type_ids AND rg.id > :after{shard_clause}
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
    """id, gid, release_group, artist_credit, barcode for Official releases."""
    if not rg_ids:
        return []
    return await _rows(
        session,
        """
        SELECT r.id, r.gid::text AS gid, r.release_group, r.artist_credit, r.barcode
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
    """id, release, position, format (name) - caller drops video formats."""
    if not release_ids:
        return []
    return await _rows(
        session,
        """
        SELECT m.id, m.release, m.position, mf.name AS format
        FROM medium m
        LEFT JOIN medium_format mf ON mf.id = m.format
        WHERE m.release IN :release_ids
        """,
        expanding=["release_ids"],
        release_ids=release_ids,
    )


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
        WHERE a.gid::text IN :mbids
        """,
        expanding=["mbids"],
        mbids=artist_mbids,
    )


# Labels

async def fetch_labels(session: AsyncSession, release_ids: list[int]) -> list[dict]:
    """release, label_name - ordered so the first per release is stable."""
    if not release_ids:
        return []
    return await _rows(
        session,
        """
        SELECT rl.release, l.name AS label_name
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


async def fetch_release_url_links(session: AsyncSession, release_ids: list[int]) -> list[dict]:
    return await _fetch_url_links(session, "l_release_url", release_ids)


async def fetch_recording_url_links(session: AsyncSession, recording_ids: list[int]) -> list[dict]:
    return await _fetch_url_links(session, "l_recording_url", recording_ids)


async def fetch_release_group_url_links(session: AsyncSession, rg_ids: list[int]) -> list[dict]:
    return await _fetch_url_links(session, "l_release_group_url", rg_ids)


async def fetch_artist_url_links(session: AsyncSession, artist_ids: list[int]) -> list[dict]:
    return await _fetch_url_links(session, "l_artist_url", artist_ids)
