# Session handoff — 2026-09-05 → 09-07

Read this top to bottom before touching anything. The dump sync is **running right now** and
will keep running without anyone attached; two AWS resources are costing money and **must**
be scaled down when it finishes.

---

## 1. RIGHT NOW — what is in flight

**Dump-sync run 3 is draining.** ECS Beat fires `drain_sync_ledger` every 5 min, the worker
applies a slice. Fully autonomous — nothing depends on a laptop or an open session.

```
ARTIST         DONE  23,700   PENDING   148,548        (as of 14:19, 2026-09-07)
RELEASE_GROUP  DONE   9,080   PENDING 1,078,694   FAILED 400
```

**Measured rates (real, taken over 2h40m — earlier estimates in the session were all wrong
because a different bug was suppressing throughput each time):**

| | rate | time to finish |
|---|---|---|
| artists | 3,558/h | **~1.7 days** |
| release groups | 1,423/h | **~32 days** |

Check progress any time:
```bash
python scripts/sync_from_dump.py --status
```

### The open decision (user was asked, has not answered)

**Scale `musicrant-app` from `db.t4g.micro` → `db.m6g.large` to make this finish in days
instead of a month.** The user explicitly pre-approved scaling *provided it is scaled back
down afterwards*. Not done yet because it needs a ~5 min API restart and they were asked to
pick the moment.

Release groups are 86% of remaining work. The bottleneck is the **app DB** (1 GB RAM, 3000
IOPS, also serving live traffic) absorbing every derive write — not the mirror, which is read
-only here and already back on micro.

If you scale up: also raise `DRAIN_RG_BATCH` (currently 40, sized for the micro), and watch
API latency for the first few ticks — a faster DB makes the drain push harder.

---

## 2. MUST DO — do not let these slip

1. **Scale both DBs back to `db.t4g.micro` when the ledger drains.** The user was explicit.
   Verify with `describe-db-instances`, do not assume. (Mirror is *already* back on micro;
   only matters if you scale it up again.)
2. **Rotate the `mb-mirror` database password.** I leaked it into the session transcript by
   running `ps -eo cmd`, which printed the full `psql` DSN. Scope is limited — public
   MusicBrainz data, separate instance, SG-restricted — but treat it as compromised. Change
   it in RDS, update `MIRROR_DATABASE_URL` in Secrets Manager, roll the ECS services.
   Also: the load script passed the DSN as argv, visible via `ps`; use `PGPASSWORD` next time.
3. **Reset the 400 `FAILED` release groups to `PENDING`** so they retry in *this* run. They
   failed before the collision guard shipped; as-is they wait for run 3 to complete and get
   folded into the next plan.

---

## 3. What was built this session

### Meilisearch search (done, live in production)
- `/search/music` used to **504 at Cloudflare's 60s timeout**. Now **0.24–0.6s warm**.
- Self-hosted on `i-08a2d796879cc39a6` (**m6g.large**, was t4g.large — t4g had no capacity in
  the AZ on restart; EBS pins us to `eu-central-1a`). Private IP `172.31.26.62`, port 7700
  reachable only from the ECS task SG. Admin via `aws ssm start-session`.
- **32.5M documents**, index is **60 GB** on disk — *not* the ~32 GB extrapolated from a 1M
  sample. **80 GB is too tight; size production volumes at 120 GB+.**
- 4 GB RAM against a 60 GB index is a 1:15 ratio — below the 1:10 the plan assumed. Cold
  queries measured up to **7.5s**; `MEILISEARCH_TIMEOUT` is 15s because of that. **The
  t4g.medium ($35/mo) sizing is not validated — re-measure before committing.**
- Ranking is *mechanically* correct but **`popularity_score` is 0 on nearly every document**
  (75 reviews in the whole DB), so `madonna vogue` returns mashups. Needs a popularity signal
  independent of reviews. **Known, deferred by the user.**
- Catalog searches (music/songs/artists) use the index; **users and posts deliberately stay
  on Postgres FTS** — they answer in <1s and moving them would trade working endpoints for a
  dependency on a single-node box. Their indexes *are* maintained, so flipping later is a
  one-liner.
- On Meilisearch error the endpoint **503s deliberately** — it does not fall back to Postgres,
  because that fallback is the >30s query it replaced.

### Catalog data fixes (done)
- **57,796 `[untitled]`/placeholder songs deleted** (0 had reviews). Two import bugs fixed:
  `[untitled]`/`[data track]` were missing from `INVALID_TRACK_TITLES`, and the filter checked
  the *track* title while a song row stores the *recording* title.
- **13,659 albums renumbered** — the delete left gaps, so Detour displayed as tracks 2,3,4,6,8.
  Renumbering is now chained inside the cleanup script so it cannot be forgotten again.
- Unverified accounts are now excluded from search (`is_indexable_user` + `fts.search_users`).

### Dump-sync ledger (done, migration 0054 applied)
`sync_runs` / `sync_items` separate *what changed* from *what has been applied*.
- `--plan` writes changed MBIDs as PENDING behind mirror-readiness guards (refuses an empty,
  shrunken, or not-actually-reloaded mirror).
- `drain_sync_ledger` claims small batches with `FOR UPDATE SKIP LOCKED` in a **210s
  time-boxed loop**, settling after each batch.
- **The watermark advances only at zero PENDING and zero IN_PROGRESS.** FAILED does not block
  it — failures fold into the next plan. This is the whole point: the old code logged a
  failed chunk and advanced anyway, losing those changes permanently.

### Mirror reloaded (done)
210/210 tables, zero failures, ~3h20m. Schema sequence 31 → 31 (no MB migration needed).
`max(last_updated)` 2026-05-30 → **2026-09-05**. +172,782 release groups, +1.07M recordings.
Watermark seeded to `2026-05-30T00:19:00.730608+00:00`.

---

## 4. Landmines — things that already bit, do not repeat

- **Three EC2 boxes existed and one got stopped by mistake, taking production search down.**
  `i-08a2d796879cc39a6` = **Meilisearch, load-bearing, must stay running**. The loader box was
  `i-01d343ff0eca8e6ba` and is now terminated. Always name the instance when saying "scale
  down" or "terminate".
- **`pg_try_advisory_lock` is session-scoped and leaks under connection pooling.** It rode a
  pooled connection into unrelated tasks and silently disabled every drain for 3 hours while
  each logged success. Now `pg_try_advisory_xact_lock`, and the drain takes no lock at all.
- **One wedged task blocks the entire worker** (`prefetch=1` + `acks_late`) — push
  notifications, feed fan-out and search indexing all froze for 9 hours. The drain now has
  `soft_time_limit=600 / time_limit=660` and Beat `expires: 280`.
- **A killed tick settles nothing**, stranding its claims until the 30-min stale reclaim —
  which only runs *inside* a drain tick. Hence the time-boxed loop.
- **`projects.musicbrainz_id` is the RELEASE mbid; `projects.release_group_mbid` is the
  release group.** Conflating them produced a confident, completely wrong diagnosis that
  Detour had been merged upstream.
- **Bulk reads of the catalog must go by id RANGE, not id list.** Measured 30× difference
  (64s vs 2s per 10k songs) — scattered ids mean random lookups the 1 GB DB cannot cache.
  Modulo sharding is ~11× *slower* per shard, not faster.
- **My laptop's DB connections drop on long queries.** Run anything long in-region or in
  short bursts with reconnect.
- **CLAUDE.md is gitignored** — notes written there stay local and never reach GitHub.

---

## 5. Known-open, lower priority

- **gid redirects**: implemented in `derive._repoint_merged_entities`. Measured **0** of our
  MBIDs were dead against the old mirror (structural — we derived from that snapshot). The
  fresh mirror is where merges since May surface, so **re-run the count now**; it is exactly
  how many albums the fix rescues.
- **Detour still shows 10 of 13 tracks** (missing Check It, Brutalist, Basketball) and the
  stale title "Bitch Call Out". Only fixed when run 3 re-derives it from the fresh mirror.
- **10,266 orphan songs** (on no project) and **2.35M songs with null/zero length** — mostly
  upstream gaps, flagged not fixed.
- **RDS `statement_timeout`** was deferred pending the search migration (see `AUDIT_LOG.md`).
  Search is off Postgres now, so it is unblocked — and would have prevented the 9-hour hang.
- **`musicrant-app` RDS is publicly accessible** behind a `/32` allowlist including stale IPs.
  Pre-launch cleanup.
- **MetaBrainz replication packets** would make future refreshes minutes instead of hours, but
  need an access token; the public path only serves a legacy range (50000–86414) that does not
  cover us.

---

## 6. Reference

```
Meilisearch box   i-08a2d796879cc39a6   m6g.large   172.31.26.62:7700   KEEP RUNNING
app DB            musicrant-app         db.t4g.micro
mirror DB         mb-mirror             db.t4g.micro
master key        SSM /musicrant/meili/master-key
search key        SSM /musicrant/meili/search-key
```

```bash
python scripts/sync_from_dump.py --status     # ledger progress
python scripts/sync_from_dump.py --drain      # drain from here instead of waiting for Beat
python scripts/cleanup_placeholder_songs.py   # report-only by default
./.venv/bin/pytest -q                         # 336 tests
uvx ruff check --select F821 . --exclude .venv # the deploy gate
```

Deploys are automatic on push to `main`: CI regenerates task definitions **from Secrets
Manager**, registers them and rolls the services. So a secret added in the AWS console now
reaches the containers without a code change — that loop silently broke hCaptcha and YouTube
for weeks before it was fixed.
