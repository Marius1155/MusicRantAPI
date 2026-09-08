# Making the biweekly dump refresh cheap

Everything here was **measured on the 2026-09-07 run** (14 weeks of MusicBrainz changes,
1,088,374 release groups, ~11h wall clock). Numbers are from that run, not estimates.

The headline: **half of that run was avoidable**, and the cause is a schema decision rather
than a hardware one.

---

## 1. Half the work comes from one UNION branch

`mirror_queries.fetch_changed_release_group_mbids` is a 12-branch UNION. Most branches fan a
*child row* change upward to the whole album. Measured contribution per branch:

| release groups pulled in | branch |
|---|---|
| **644,688** | **`label`** |
| 393,463 | `recording` |
| 287,935 | `release` |
| 268,861 | `track` |
| 222,696 | `medium` |
| 215,342 | `l_release_url` |
| 168,454 | `release_label` |
| 147,738 | `recording_tag` |
| 119,656 | `l_recording_url` |
| 30,159 | `release_group_tag` |
| 25,593 | `l_release_group_url` |
| 201,184 | `release_group` (the album row itself) |

Deduplicated against every other branch:

```
1,088,374   the run's actual size
  549,405   union WITHOUT the label branch
  538,969   pulled in by `label` ALONE   <-- 50% of the run
```

**538,969 albums were fully re-derived because a label row's `last_updated` moved** - not the
album, not its tracks, not its recordings. Each one costs ~15 mirror queries plus a rewrite of
the project, its songs, artists, junctions, genres, links and `search_text`, plus a
Meilisearch push. All to maybe update `Project.record_label`, a single varchar that is
usually unchanged.

---

## 2. The fix: normalise labels into a table

`record_label` is a `String(500)` on `projects`. Every other shared entity (artist, genre) is
already a table; the label is the anomaly. Measured:

| | |
|---|---|
| projects carrying a label | 2,789,321 |
| **distinct label names** | **229,877** |
| duplication | **~12 copies of each name** |
| `ix_projects_record_label` | 35 MB |
| labels in the mirror | 348,690, **each with a stable MBID** |

### Why this kills the fan-out rather than working around it

With `projects.label_id -> labels.id`, a label rename is **one UPDATE of one row**. Nothing
about any album changes, so the album never needs re-deriving, so the `label` branch comes out
of release-group change detection entirely. It is replaced by a separate, cheap "changed
labels" sync - exactly how artists are already handled.

### Shape

- `labels` table keyed on the **MusicBrainz label MBID**, not the name. Keying on the gid means
  a rename is genuinely one UPDATE; keying on the name would make a rename look like a new
  label and reintroduce the problem.
- `projects.label_id` FK, nullable (a release need not name a label).
- `mirror_queries.fetch_changed_label_mbids` + `derive_labels`, mirroring `derive_artists`.
- **Delete the `label` branch** from `fetch_changed_release_group_mbids`.
- **Keep the `release_label` branch** (168,454) - that is the *association* changing, i.e. this
  album is now on a different label, which genuinely does affect the album.
- Migration: create the table, populate from the mirror's `label` rows we reference, backfill
  `label_id` by matching the current varchar, then drop `record_label` and its 35 MB index.
  Do the backfill by id RANGE, never id list (see IMPORT_SCALING_JOURNEY.md).

### Bonus, not the point but real

- ~2.79M duplicated strings collapse to 229,877 rows.
- Labels become a first-class entity, so "browse by label" is then a join rather than a
  `LIKE` over a varchar.
- No more spelling drift between rows that mean the same label.

---

## 3. Second-tier fan-out - MEASURED, and NOT worth fixing

The raw per-branch counts suggested `recording_tag` (147,738) and `l_recording_url`
(119,656) were worth ~25% of a run. They are not. Measured with the `label` branch already
removed, counting only release groups these branches pull in that **no other branch already
would**:

```
   505,859   all other branches
   549,405   + recording_tag + l_recording_url
    43,546   unique to the two combined     <-- 7.9% of the run
    31,528     unique to recording_tag alone
    10,248     unique to l_recording_url alone
```

Almost every album a tag vote or a streaming-link edit touches is already being re-derived
because of `recording`, `track` or `release` - which genuinely do change the album.

**7.9% is not worth the fix.** It would need a song-level derive path that does not exist,
recording->song mapping through the merge map, and new failure modes for songs whose album
was never imported: 3-4h in the most correctness-sensitive code, to save ~27 min on a full
refresh or **~4 min on a biweekly one**. Label normalisation was 50% for comparable effort.

Revisit only if the derive gets cheap enough that 8% starts to matter, or if a future dump
shows a very different distribution - the measurement is one query
(`git log` for scripts/, or re-run the per-branch counts) and should be redone rather than
assumed.

## 4. Concurrency: ~112 is the ceiling, and it is contention

Measured on this run, at a fixed hardware configuration:

| concurrent drain processes | throughput |
|---|---|
| ~112 | **95,000-104,000 rg/h** |
| ~144 | ~95,000 rg/h (no gain) |
| ~312 | **75,500 rg/h (worse)** |

At ~312, `pg_stat_activity` on the app DB showed:

```
active | Lock | transactionid    95 backends   <-- blocked on each other
active | IO   | DataFileRead     26
idle   | Client | ClientRead    160
```

Both databases sat at ~50% CPU and the workers at 7-19%. This is
IMPORT_SCALING_JOURNEY.md Stage 3 again - popular artists recur across release groups and
`upsert_artists` takes exclusive row locks on them. **More hardware cannot fix it**; a
c7i.4xlarge was added mid-run, contributed nothing, and was terminated.

**Do not chase a Fargate vCPU quota increase for this.** It is not the constraint.

The real fix is shrinking the artist-upsert critical section further - skip the UPDATE when
the row is unchanged, or dedupe artists across concurrent workers before writing.

---

## 5. Re-derivation is inherently costlier than the first import

The full import INSERTed into near-empty tables. A refresh UPDATEs into a 31 GB database with
27M songs: every changed row writes a new tuple, marks the old one dead, updates every index
pointing at it, and leaves work for autovacuum. Expect **several times the per-album cost of
the original import**. This is Postgres MVCC, not a misconfiguration, and no setting removes
it - which is exactly why cutting the *number* of albums touched (sections 1-3) is where the
wins are.

---

## 5b. Expect autovacuum to take a cut, and let it

Measured ~7h into the run, with 672,675 albums re-derived:

| table | live | dead | |
|---|---|---|---|
| songs | 27.7M | 3,269,535 | 10.6% |
| project_songs | 30.5M | 1,895,403 | 5.9% |
| song_artists | 32.6M | 1,768,210 | 5.1% |
| projects | 3.65M | 377,366 | 9.4% |

Three autovacuum workers were running concurrently (songs for 46 min, projects for 10) and
throughput drifted from ~96,000 to ~83,000 rg/h - about 14%.

**Do not disable or throttle autovacuum to win that back.** The dead tuples are produced by
the re-derivation itself; suppressing the cleanup makes every later update slower as bloat
grows, and leaves a bloated database behind afterwards. Budget the ~15% instead.

## 6. Operational recipe

- **The mirror must be scaled up for the run.** At `db.t4g.micro` it has 1 GB of RAM against
  66 GB of data and OOM-restarts about every 90 minutes, taking the drain down with it. This is
  not a tuning preference; the micro cannot serve derivation at all.
- **Use `db.r7g.4xlarge`, not `db.m7g.8xlarge`.** RAM is what the mirror needs, not cores - it
  ran at 46% CPU with 86 GB of 128 GB free. Same 128 GB for **$2.329/h vs $3.205/h**, a 27%
  saving. CPU would sit near 90%, which is the desirable state.
- **App DB `db.m7g.large` is enough.** It ran at ~50% and was never the limit.
- **Do not use Beat to drain a bulk backlog.** Beat emits one `drain_sync_ledger` message every
  5 minutes with `expires: 280`, so extra workers sit idle - that cron is the ceiling, roughly
  2,400 rg/h. Run `sync_from_dump.py --drain` as one-off ECS tasks instead; `FOR UPDATE SKIP
  LOCKED` makes any number of them safe, and they can join or leave a run in progress.
- **Drop the GIN indexes** - already done permanently in migration 0062, since search is on
  Meilisearch.
- **Scale everything back down afterwards.** The mirror alone is ~$77/day if left up.

## 7. What the biweekly should cost

| | release groups | duration | approx cost |
|---|---|---|---|
| naive 1/7th of this run | ~155,000 | ~1.6h | ~$8 |
| **after the label fix** | **~78,000** | **~50 min** | **~$4** |

⚠️ **Label edits do not scale with the window.** One edit to a large label drags its entire
catalogue in whether the window is 2 weeks or 14. So an unfixed biweekly run can still be
disproportionately large - which is why section 2 matters more than this table does.

---

# Implementation plan (awaiting go-ahead)

## Blast radius: small

`record_label` appears in exactly six places:

```
app/models/music.py:135          the column
app/imports/musicbrainz/derive.py:466      sets it
app/imports/musicbrainz/importers.py:70,287,296   ParsedProject + upsert dicts
app/schemas/detail.py:37         the API response field
```

Nothing else reads it. No feed, ranking, search or client logic depends on it.

## Phase 1 - labels table + FK (this is the 50% win)

**Schema.** `labels` keyed on the MusicBrainz gid, because identity must survive a rename:

```python
class Label(Base):
    __tablename__ = "labels"
    id:             Mapped[int] = mapped_column(primary_key=True)
    musicbrainz_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    name:           Mapped[str] = mapped_column(String(500), index=True)
    # label_type / area can follow later; not needed for the fan-out fix
```

plus `projects.label_id -> labels.id`, nullable, indexed.

**Migration 0063** creates the table and adds the nullable FK column. Adding a nullable
column with no default is metadata-only on PG11+, so it is instant even on 3.6M rows. The
migration does NOT touch the mirror - populating from the mirror is a script's job.

**`scripts/backfill_labels.py`**, run once, resumable, in-region:
1. Insert the mirror's labels (gid, name) into `labels`.
2. Set `projects.label_id` by matching the existing `record_label` string to `labels.name`,
   **by id RANGE, never id list** (measured 30x difference - see IMPORT_SCALING_JOURNEY.md).
3. Ambiguity: only 9,943 of 348,690 mirror label names are shared by more than one label
   (~3%). Resolve those deterministically (lowest gid) and let the next derive of that album
   correct it via the real gid. The backfill is approximate by construction - the varchar is
   all the information we currently hold - and it converges.

**Code changes:**
- `mirror_queries.fetch_labels` also returns the label gid.
- `ParsedProject.record_label` -> `label_mbid` + `label_name`.
- `importers.upsert_project` resolves/upserts the label and sets `label_id`.
- `derive_labels` + `mirror_queries.fetch_changed_label_mbids`, mirroring `derive_artists`.
- **Delete the `label` branch** from `fetch_changed_release_group_mbids`. Keep
  `release_label` - that is the association changing, which genuinely affects the album.
- `SyncItemKind.LABEL` so labels drain through the same ledger as artists (enum migration).
- **`schemas/detail.py` keeps `record_label: str | None`**, now sourced from the join. The
  API contract does not change, so the mobile client needs no release.

**Phase 2, only after Phase 1 is verified in production:** drop `projects.record_label` and
its 35 MB index. Deliberately a separate migration - keeping the varchar through the
transition means Phase 1 is reversible without data loss.

## Phase 3 - the other two fan-out branches

- **`recording_tag` (147,738 release groups)** - a genre vote on one recording currently
  re-derives the whole album. Genres are already a junction table, so refresh the tag counts
  in place instead.
- **`l_recording_url` (119,656)** - streaming links, bulk-rewritten by MusicBrainz bots. A
  Spotify URL correction should update the link row, not rebuild the album.

Together these are another ~25% of a run's volume, though they overlap with each other and
with `recording`, so the marginal saving is smaller than the raw numbers suggest - it needs
the same "unique to this branch" measurement that was done for `label` before committing.

## Effort

| | |
|---|---|
| Phase 1 code + migration + tests | ~4-6h |
| Phase 1 backfill runtime (2.79M rows) | ~30-60 min, needs the app DB scaled up |
| Phase 2 (drop the varchar) | ~30 min, after verification |
| Phase 3 | ~3-4h |

## Sequencing note

The backfill wants the app DB on `m7g.large`, so the cheapest time to run Phase 1 is
**bundled with the next dump refresh**, when it is scaled up anyway - rather than scaling up
separately just for the backfill.
