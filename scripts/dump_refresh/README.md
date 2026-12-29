# Dump refresh runbook

Refreshes the catalog from a new MusicBrainz full export. The mirror is rebuilt on the box's
local NVMe instead of the `mb-mirror` RDS instance, and the box drains the sync ledger into the
app DB. Run it every two weeks.

## Files

| File | What |
|---|---|
| `asg_userdata.sh` | Launch-template user data. Full bootstrap: NVMe Postgres, dump download, venv, `app.env` from the `musicrant/app` secret, mirror load, plan, then 3 drainers. Set `BUCKET` and `DUMP` at the top. |
| `box_userdata.sh` | Older one-off bootstrap (no auto-load, no drain). Kept for manual runs. |
| `download.sh` | Downloads and verifies the dump on the box, saving every new ~10% to the bucket (`dump/`). A replacement box continues from there. |
| `load_mirror.sh`, `load_tables.py` | Load the dump's tables listed in `tables.txt`, with `pre.sql` (schema) before and `post.sql` (indexes) after. |
| `tables.txt`, `pre.sql`, `post.sql` | The mirror's table list and schema, taken from the old RDS mirror. |
| `plan.sh` | Plans the run once the mirror is loaded. Skips planning when a run is already open, so a replacement box resumes it, and stops when the dump is already applied. |
| `drain.sh` | `drain.sh <processes> <deadline-sec, 0 = until empty>`: starts `sync_from_dump.py --drain` workers. |
| `status.sh` | Run locally: read-only report on the box, the ledger, the app DB and the services. |
| `on_box.sh` | Run locally: runs the script on stdin as root on the box, over SSM. |
| `watchdog.sh` | Cron every 10 min: restarts the drainers when none run or none logged in 15 min, requeueing IN_PROGRESS and connection-error items. Touches `/data/DRAIN_FINISHED` when the ledger is empty. |

## Steps

0. Leave the app DB off. The box downloads the dump and loads the mirror without it, then waits.
   Start the DB when auto.log says `MIRROR READY`. In late December 2026 MetaBrainz served 0.8 MB/s
   instead of the usual 8, so the download alone took almost 3 h. Nothing is downloaded on the Mac.
1. Upload to the scratch bucket: `api.tgz` (the API tree), and under `box/` the files above.
2. Check that the ECS worker and beat services are at 0, and keep them there until the run is
   `COMPLETED`: Beat drains an open run every 5 minutes, and without a mirror its items fail.
   To review the plan before anything is applied, upload an empty `box/hold`; the box plans,
   then waits until it is deleted.
3. Create a launch template from `asg_userdata.sh` and an Auto Scaling group, desired 1, mixed
   instances 100% spot, `price-capacity-optimized`, types r7gd/m7gd/m6gd/r6gd `.large`, subnets
   in all three AZs, capacity rebalance **off**, `AZRebalance` suspended. The instance profile
   needs S3 read on the bucket, write on its `dump/` folder, the `musicrant/app` secret and SSM.
4. Wait. A spot reclaim costs one mirror reload (~1 h, ~$0.10): the ASG launches a new box, it
   reloads and resumes from the ledger.
5. When the run is `COMPLETED`: push the search backlog (`scripts/reindex_backlog.py` with
   `MEILISEARCH_URL` set, Meilisearch box started), then set the ASG to 0 and delete it, the
   launch template and the bucket contents. Stop the app DB if nothing else needs it.

## Numbers from the 2026-12 run (dump 2026-12-16, about 3.5 months of changes)

- Ledger: 626,918 release groups, 185,538 artists, 12,825 labels. 39 failed (value too long).
- App DB is a db.t4g.micro. With EBS burst: ~137k release groups/h for new albums, ~16-27k/h
  for updates; without burst ~8k/h. 3 drainers; more only adds IO wait.
- The micro restarts on low memory under sustained load. Drainers then hang on dead
  connections, which is what the watchdog is for.
- Spot was reclaimed 5 times in eu-central-1c in ~30 h. Use all three AZs.
- Total cost ~$4.

## Numbers from the 2026-12-27 run (dump 2026-12-26, 10 days of changes)

- Ledger: 132,481 release groups, 20,770 artists, 1,330 labels. 39 failed (value too long).
- Import 5 h, including a 22 min app DB freeze and one spot reclaim (37 min until it resumed).
  New albums ~110k/h, updates 13-20k/h. Search push: 380k documents, about 40 min including indexing.
- Total cost ~$1.

## Lessons

- `derive_fingerprint` (migration 0092) skips an album whose mirror rows are unchanged before
  any app-DB write: 60 unchanged albums took 1.8 s instead of 11 s. Set
  `DERIVE_IGNORE_FINGERPRINT=1` to force a full re-derive.
- Mirror queries compare uuid to uuid (`gid = ANY(CAST(:x AS uuid[]))`); `gid::text` seq-scans.
- A release MusicBrainz moves into another release group used to fail the batch on
  `projects_musicbrainz_id_key`; `upsert_project` now frees it on the old album first.
- Start long jobs on the box with `systemd-run`, not `nohup ... &` inside an SSM command: the search push
  died when the command that launched it timed out.
- Always check `alembic_version` after applying a migration by hand: the API runs
  `alembic upgrade head` on start, so a non-idempotent migration whose change is already
  there crash-loops the deploy.
