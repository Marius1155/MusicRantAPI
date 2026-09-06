"""Sync-by-id semantics: does the index end up matching Postgres?

Every indexing call is "make the index match the database for these ids", so create, edit
and delete are the same operation and a caller cannot pick the wrong one. The cases worth
pinning are the removals - a document left behind for a row that is gone still ranks, then
hydrates from Postgres to nothing, and for a deleted account that is a privacy problem
rather than a stale cache.
"""
import asyncio
from types import SimpleNamespace

from app.core.config import settings
from app.search import indexing, meili


class _FakeDB:
    """Stands in for the session: returns preloaded rows for any select()."""

    def __init__(self, rows):
        self._rows = rows

    async def execute(self, *_a, **_kw):
        rows, self._rows = self._rows[0], self._rows[1:]
        return SimpleNamespace(
            all=lambda: rows,
            scalars=lambda: SimpleNamespace(all=lambda: rows),
        )


class _Captured:
    """Records what would have been sent to Meilisearch."""

    def __init__(self):
        self.added, self.deleted = [], []

    def install(self, monkeypatch):
        monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")

        async def add(index, docs):
            self.added.append((index, docs))

        async def delete(index, ids):
            self.deleted.append((index, ids))

        monkeypatch.setattr(meili, "add_documents", add)
        monkeypatch.setattr(meili, "delete_documents", delete)
        return self


def _user(uid, **kw):
    base = dict(id=uid, username=f"u{uid}", display_name="X", followers_count=0,
                is_active=True, is_verified=True, deleted_at=None)
    return SimpleNamespace(**{**base, **kw})


def _review(rid, **kw):
    base = dict(id=rid, search_text="text", popularity_score=0.0, is_deleted=False)
    return SimpleNamespace(**{**base, **kw})


# --- catalog ---------------------------------------------------------------

def test_a_row_that_still_exists_is_upserted(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[(1, "Detour", 5.0)], [(1, "Kim Petras")]])
    added, removed = asyncio.run(indexing.sync_catalog(db, "songs", [1]))
    assert (added, removed) == (1, 0)
    assert cap.added[0][1][0]["id"] == "songs-1"


def test_a_merged_away_song_has_its_document_removed(monkeypatch):
    """song_merge deletes the loser row. Asking to sync it must produce a deletion, not a
    no-op - otherwise the merged-away song keeps ranking and hydrates to a blank result."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[(10, "Winner", 1.0)], [(10, "Artist")]])   # id 11 is gone
    added, removed = asyncio.run(indexing.sync_catalog(db, "songs", [10, 11]))
    assert (added, removed) == (1, 1)
    assert cap.deleted[0][1] == ["songs-11"]


def test_nothing_is_sent_when_meilisearch_is_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "")
    db = _FakeDB([])
    assert asyncio.run(indexing.sync_catalog(db, "songs", [1])) == (0, 0)


def test_duplicate_ids_are_collapsed(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[(1, "A", 0.0)], [(1, "Artist")]])
    asyncio.run(indexing.sync_catalog(db, "songs", [1, 1, 1]))
    assert len(cap.added[0][1]) == 1


# --- users -----------------------------------------------------------------

def test_a_soft_deleted_account_is_removed_not_reindexed(monkeypatch):
    """DELETE /users/me makes the account inaccessible immediately, so the profile has to
    leave search now - not when the purge job runs 30 days later."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_user(1, deleted_at="2026-09-01")]])
    added, removed = asyncio.run(indexing.sync_users(db, [1]))
    assert (added, removed) == (0, 1)
    assert cap.deleted[0][1] == [1]


def test_a_pruned_unverified_account_is_removed(monkeypatch):
    """prune_unverified_accounts hard-deletes the row; the id then resolves to nothing."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[]])
    added, removed = asyncio.run(indexing.sync_users(db, [42]))
    assert (added, removed) == (0, 1)
    assert cap.deleted[0][1] == [42]


def test_an_unverified_account_is_not_indexed(monkeypatch):
    """Signup no longer indexes; /verify-email does. A row that never verifies must not
    appear, and if one were already indexed a re-sync must remove it."""
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_user(9, is_verified=False)]])
    added, removed = asyncio.run(indexing.sync_users(db, [9]))
    assert (added, removed) == (0, 1)
    assert cap.deleted[0][1] == [9]


def test_a_live_account_is_upserted(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_user(3)]])
    assert asyncio.run(indexing.sync_users(db, [3])) == (1, 0)
    assert cap.added[0][1][0]["username"] == "u3"


# --- posts -----------------------------------------------------------------

def test_a_deleted_post_is_removed(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_review(7, is_deleted=True)]])
    added, removed = asyncio.run(indexing.sync_posts(db, [7]))
    assert (added, removed) == (0, 1)
    assert cap.deleted[0][1] == [7]


def test_editing_a_post_reindexes_it(monkeypatch):
    cap = _Captured().install(monkeypatch)
    db = _FakeDB([[_review(7, search_text="edited words")]])
    asyncio.run(indexing.sync_posts(db, [7]))
    assert cap.added[0][1][0]["text"] == "edited words"


# --- best_effort -----------------------------------------------------------

def test_best_effort_swallows_a_meilisearch_outage(monkeypatch):
    """Catalog derivation must not fail because the index is unreachable - the Postgres
    write is the real work and the index is rebuildable from it."""
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")

    async def boom():
        raise meili.MeiliError("unreachable")

    asyncio.run(indexing.best_effort(boom()))   # must not raise


def test_best_effort_does_not_hide_other_errors(monkeypatch):
    """Only Meilisearch failures are tolerated; a bug in our own code should surface."""
    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")

    async def boom():
        raise ValueError("a real bug")

    try:
        asyncio.run(indexing.best_effort(boom()))
    except ValueError:
        return
    raise AssertionError("best_effort swallowed a non-Meilisearch error")


# --- query path -------------------------------------------------------------

def test_music_search_uses_the_index_when_configured(monkeypatch):
    """search_music must return (content_type, id) pairs whichever backend answers, because
    services.search hydrates from Postgres on that contract."""
    from app.search import fts

    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")

    async def fake_search(index, query, **kw):
        assert index == meili.CATALOG_INDEX
        assert kw["distinct"] == "dedup_key"      # blended search dedupes
        return [{"content_type": "songs", "entity_id": 7},
                {"content_type": "projects", "entity_id": 9}]

    monkeypatch.setattr(meili, "search", fake_search)
    got = asyncio.run(fts.search_music(None, "vogue", limit=20, offset=0))
    assert got == [("songs", 7), ("projects", 9)]


def test_the_artist_picker_does_not_dedupe(monkeypatch):
    """dedup_key for an artist is just the name, so distinct would collapse genuinely
    different artists who share one."""
    from app.search import fts

    monkeypatch.setattr(settings, "MEILISEARCH_URL", "http://stub:7700")
    seen = {}

    async def fake_search(index, query, **kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(meili, "search", fake_search)
    asyncio.run(fts.search_artists(_FakeDB([[]]), "nirvana", limit=5, offset=0))
    assert seen["distinct"] is None
    assert seen["content_type"] == "artists"


def test_postgres_is_used_when_the_index_is_unconfigured(monkeypatch):
    """Unset MEILISEARCH_URL keeps dev and tests on the in-database path."""
    from app.search import fts

    monkeypatch.setattr(settings, "MEILISEARCH_URL", "")
    called = {}

    async def fake_pg(session, query, *, limit, offset):
        called["yes"] = True
        return []

    monkeypatch.setattr(fts, "_search_music_postgres", fake_pg)
    asyncio.run(fts.search_music(None, "vogue", limit=20, offset=0))
    assert called.get("yes")
