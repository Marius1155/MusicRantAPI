# Dump-sync run 3 — COMPLETE (2026-09-08 01:06 UTC)

Nothing is in flight. Everything scaled up for this run has been scaled back down.
Read this before touching the search box tomorrow — there is one thing in progress there.

## Result

| | |
|---|---|
| Release groups derived | **1,087,692** of 1,088,374 |
| Artists derived | **172,738** |
| Failed (carried into the next run) | **582** (0.05%) |
| Watermark advanced to | **2026-09-05 00:25:19+00** |
| Wall clock | ~12h (01:00 → 01:06 next day) |
| Cost | ~$75 |

Catalog after: **3,715,134 projects / 28,019,846 songs / 1,885,756 artists**
(+83,163 projects, +323,083 songs).

Throughput went from **~200 rg/h to ~95,000 rg/h** — a crash-looping 1 GB mirror and a
5-minute cron were the whole problem. See DUMP_SYNC_OPTIMIZATIONS.md.

## ⚠️ Meilisearch is STOPPED and has a queue

`i-08a2d796879cc39a6` was stopped at the owner's request. **Start it when you want search
back.** Stopped it costs only EBS (~$8/mo); the private IP `172.31.26.62` survives stop/start
so `MEILISEARCH_URL` is still correct.

Two things to know when you start it:

1. **~20,553 indexing tasks were still queued.** Meilisearch persists its task queue to disk,
   so it resumes automatically - but it will be busy catching up for a while, and search
   results will be incomplete until it does. Check with:
   `curl -H "Authorization: Bearer $MASTER" 'localhost:7700/tasks?statuses=enqueued,processing&limit=0'`
2. **It was mid-batch when stopped** (batch 243: 4,582 tasks / 912,986 documents, 48.9%).
   Meilisearch batches are transactional, so that batch rolls back and re-processes from the
   start. Nothing is corrupted; it just redoes ~75 min of work.

**While it is stopped every `/search/*` endpoint returns 503.** There is no Postgres fallback
any more - migration 0062 dropped the GIN indexes because search moved to Meilisearch. This is
expected, not a regression.

**Disk was at 72% (29 GB free of 100 GB) and grew ~4 GB during one batch.** Watch it as the
queue drains. The handoff's "size production volumes at 120 GB+" note is well founded.

## State now

| thing | state |
|---|---|
| `mb-mirror` | db.t4g.micro |
| `musicrant-app` | db.t4g.micro |
| ECS | 3 tasks (api, worker, beat). All drain tasks stopped. |
| EC2 | only `i-08a2d796879cc39a6`, **stopped** |
| Drain EC2 + its IAM role | terminated and deleted |
| Migrations | **0061 (head)** — `ix_song_artists_artist_release`, 1,132 MB, applied while the app DB was still large |

## Open items

1. **`MEILISEARCH_API_KEY` is currently the master key.** It had been the read-only *search*
   key, so every index write silently 403ed. Swap it for a scoped write key when convenient -
   one secret value plus a service roll.
2. **582 failed items** fold into the next plan automatically. 516 are
   `projects_musicbrainz_id` collisions: MusicBrainz merged two release groups we had both
   imported, so `_repoint_merged_entities` correctly refuses to re-point, but the winner's
   derive then sets `musicbrainz_id` to a release MBID the stale row still holds. The guard
   covers `release_group_mbid`; the *release* MBID has its own unique index and is not
   covered. Those duplicate albums need a real merge eventually.
3. **`finalize_if_drained` has a race.** Five drainers passed its check concurrently and each
   ran a full `_reconcile_index` over all 1.08M release groups - which is why the Meilisearch
   queue is 20k deep. It is idempotent so nothing broke, but it should take an advisory lock
   or use a conditional UPDATE.
4. **Label normalisation** - halves every future refresh. Plan is in
   DUMP_SYNC_OPTIMIZATIONS.md, awaiting go-ahead.
