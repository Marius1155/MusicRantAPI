# Dump refresh runbook

Refreshes the catalog from a new MusicBrainz full export. The mirror is rebuilt on the box's
local NVMe instead of the `mb-mirror` RDS instance, and the box drains the sync ledger into the
app DB. Run it every two weeks.

## Files

| File | What |
|---|---|
| `asg_userdata.sh` | Launch-template user data. Full bootstrap: NVMe Postgres, dump download, venv, `app.env` from the `musicrant/app` secret, mirror load, then 3 drainers. Set `BUCKET` and `DUMP` at the top. |
| `box_userdata.sh` | Older one-off bootstrap (no auto-load, no drain). Kept for manual runs. |
| `load_mirror.sh`, `load_tables.py` | Load the dump's tables listed in `tables.txt`, with `pre.sql` (schema) before and `post.sql` (indexes) after. |
| `tables.txt`, `pre.sql`, `post.sql` | The mirror's table list and schema, taken from the old RDS mirror. |
| `drain.sh` | `drain.sh <processes> <deadline-sec, 0 = until empty>`: starts `sync_from_dump.py --drain` workers. |
| `watchdog.sh` | Cron every 10 min: restarts the drainers when none run or none logged in 15 min, requeueing IN_PROGRESS and connection-error items. Touches `/data/DRAIN_FINISHED` when the ledger is empty. |

## Steps

1. Upload to the scratch bucket: `api.tgz` (the API tree), and under `box/` the files above.
2. Plan the run against the new mirror: `sync_from_dump.py --plan` (needs a loaded mirror, so
   either let the first box do it by hand or plan from a box started with `box_userdata.sh`).
3. Create a launch template from `asg_userdata.sh` and an Auto Scaling group, desired 1, mixed
   instances 100% spot, `price-capacity-optimized`, types r7gd/m7gd/m6gd/r6gd `.large`, subnets
   in all three AZs, capacity rebalance **off**, `AZRebalance` suspended. The instance profile
   needs S3 read on the bucket, the `musicrant/app` secret and SSM.
4. Wait. A spot reclaim costs one mirror reload (~1 h, ~$0.10): the ASG launches a new box, it
   reloads and resumes from the ledger.
5. When the run is `COMPLETED`: push the search backlog (`scripts/reindex_backlog.py` with
   `MEILISEARCH_URL` set, Meilisearch box started), then set the ASG to 0 and delete it, the
   launch template and the bucket contents. Stop the app DB if nothing else needs it.

## Numbers from the 2026-12 run (dump 2026-12-16, 7 months of changes)

- Ledger: 626,918 release groups, 185,538 artists, 12,825 labels. 39 failed (value too long).
- App DB is a db.t4g.micro. With EBS burst: ~137k release groups/h for new albums, ~16-27k/h
  for updates; without burst ~8k/h. 3 drainers; more only adds IO wait.
- The micro restarts on low memory under sustained load. Drainers then hang on dead
  connections, which is what the watchdog is for.
- Spot was reclaimed 5 times in eu-central-1c in ~30 h. Use all three AZs.
- Total cost ~$4.

## Lessons

- `derive_fingerprint` (migration 0092) skips an album whose mirror rows are unchanged before
  any app-DB write: 60 unchanged albums took 1.8 s instead of 11 s. Set
  `DERIVE_IGNORE_FINGERPRINT=1` to force a full re-derive.
- Mirror queries compare uuid to uuid (`gid = ANY(CAST(:x AS uuid[]))`); `gid::text` seq-scans.
- A release MusicBrainz moves into another release group used to fail the batch on
  `projects_musicbrainz_id_key`; `upsert_project` now frees it on the old album first.
- Always check `alembic_version` after applying a migration by hand: the API runs
  `alembic upgrade head` on start, so a non-idempotent migration whose change is already
  there crash-loops the deploy.
