# Meilisearch (self-hosted search index)

Postgres FTS is unusable on the catalog: `taylor` and `love` measured **>30s**, `kim petras
detour` **~16.8s**. `ORDER BY ts_rank(...)` must heap-fetch every matching row's tsvector
because GIN doesn't store it, and the blended search unions seven tables. RUM (the
in-Postgres fix) isn't on RDS, and managed engines run $200-12,000/mo at this doc count.

Meilisearch is **disk-backed (LMDB, memory-mapped)**, so RAM is a latency knob rather than a
hard cap — low RAM means slower queries, never a crash. That is what lets ~32M docs run on a
small box. Typesense would hold the whole index in RAM (15-25GB) and cost far more.

**Current index size** (measured 2026-09-05): 27,192,352 songs + 3,557,624 projects +
1,776,051 artists ≈ **32.5M docs**, plus 7 users and 59 posts. The video and event tables are
empty, so they contribute nothing yet.

## Cost

| | |
|---|---|
| Spike (t4g.large 8GB + 100GB gp3) | a few dollars — **Stop** it when idle |
| Target steady state (t4g.medium 4GB + 80GB gp3) | **≈$35/mo** |
| Fallback if 4GB latency disappoints (t4g.large) | ≈$62/mo |
| Stopped instance | ≈$7-8/mo (EBS only; the index survives) |

**Stop, never Terminate.** Terminate deletes the EBS volume and the index with it. Rebuilding
from Postgres takes hours. Snapshot first if you ever do terminate.

## Why the spike box is bigger than the target

Indexing uses up to ⅔ of RAM — it is the memory-hungry phase, not serving. Build the index on
8GB, then downsize to 4GB and measure serving latency there. Same "spin up big for the import,
scale back down" pattern as the MusicBrainz import.

---

## Provisioned instance (spike, created 2026-09-05)

| | |
|---|---|
| Instance | `i-08a2d796879cc39a6` — t4g.large (8GB), 100GB gp3, eu-central-1a |
| Private IP | `172.31.26.62` — this is what `MEILISEARCH_URL` should point at |
| Security group | `sg-03ad554121b07f02d` — 7700 from the ECS task SG only, no public ingress |
| IAM role / profile | `musicrant-meili-ssm` |
| Meilisearch | **v1.53.1**, `MEILI_ENV=production`, data in `/var/lib/meili` |
| Master key | SSM `/musicrant/meili/master-key` (write access; stays on the box) |
| Search key | SSM `/musicrant/meili/search-key` (`search` on catalog/users/posts — this is the app's) |
| Repo checkout | `/opt/musicrant`, venv at `/opt/musicrant/.venv` |
| Run wrapper | `/opt/musicrant/meili-run.sh <backfill args>` — loads the app secret, points at localhost |

Access: `aws ssm start-session --target i-08a2d796879cc39a6` (no SSH, no key pair, no inbound port).

Two dependencies that are easy to miss:
- **RDS ingress**: the box's SG must be allowed on 5432 (`sg-0e7a442173b37869a`). Added 2026-09-05;
  revoke it when the spike ends.
- **Architecture**: this box is **arm64** (Graviton, which is what makes ~$35/mo possible) while the
  app image in ECR is **x86_64**. The app container therefore cannot run here - hence the separate
  venv rather than reusing the deploy image.

## 1. Provision

Real values for this account — no placeholders to fill in:

```
REGION=eu-central-1
VPC=vpc-0bc0f5403e40df8c6          # same VPC as RDS and ECS
SUBNET=subnet-07b3044f7a2bbadce    # eu-central-1a
ECS_TASK_SG=sg-037d6d0775124c979   # the API tasks; the only thing that may reach 7700
```

**Security group** — inbound 7700 from the ECS task SG only, nothing from the internet:

```bash
MEILI_SG=$(aws ec2 create-security-group --group-name musicrant-meili \
  --description "Meilisearch; reachable only from the ECS tasks" \
  --vpc-id vpc-0bc0f5403e40df8c6 --region eu-central-1 \
  --query GroupId --output text)

aws ec2 authorize-security-group-ingress --group-id $MEILI_SG \
  --protocol tcp --port 7700 --source-group sg-037d6d0775124c979 --region eu-central-1
```

**Access the box via SSM Session Manager, not SSH and not an IP allowlist.** Your egress IP
rotated three times in one hour on 2026-08-31 and broke a live database session mid-task; an
IP-pinned rule will keep breaking, and SSM needs no inbound port at all. Attach an instance
profile with `AmazonSSMManagedInstanceCore`, then `aws ssm start-session --target <id>`.

Launch a **t4g.large** (ARM — Meilisearch publishes arm64 images) on Amazon Linux 2023 arm64,
with a **100GB gp3** root or data volume for the spike. Size the real volume from the Step 4
measurement rather than guessing.

## 2. Run Meilisearch

**Pin an explicit version tag — never `:latest`.** Check the current stable tag on Docker Hub
and record which one you used here, because the index format is version-coupled and a silent
upgrade on reboot can force a reindex.

**Minimum v1.12**: `app/search/meili.py` passes `distinct` as a *per-search* parameter, which
older versions don't accept. The index-level `distinctAttribute` is not an acceptable
substitute — it is global and would also dedupe the artist picker, collapsing genuinely
different artists who share a name.

```bash
# Master key: generated on the box, stored in SSM, never in a shell history or a repo.
aws ssm put-parameter --name /musicrant/meili/master-key --type SecureString \
  --value "$(openssl rand -hex 32)" --region eu-central-1

MASTER=$(aws ssm get-parameter --name /musicrant/meili/master-key --with-decryption \
  --query Parameter.Value --output text --region eu-central-1)

sudo docker run -d --name meili --restart unless-stopped \
  -p 7700:7700 -v /var/lib/meili:/meili_data \
  -e MEILI_MASTER_KEY="$MASTER" -e MEILI_ENV=production \
  getmeili/meilisearch:vX.Y.Z          # <- record the pinned tag
```

## 3. Keys

The app gets a **search-only key**. The master key never leaves the box — it can create keys,
drop indexes and read everything.

```bash
curl -s -X POST "http://localhost:7700/keys" -H "Authorization: Bearer $MASTER" \
  -H 'Content-Type: application/json' -d '{
    "description": "musicrant api - search only",
    "actions": ["search"],
    "indexes": ["catalog", "users", "posts"],
    "expiresAt": null
  }'
```

The **backfill** needs write access (`documents.add`, `indexes.create`, `settings.update`), so
run it with the master key from the box itself — not with the app's key, and not from a laptop.

## 4. Backfill and measure

```bash
python scripts/backfill_meilisearch.py --check              # health + doc counts + estimate
python scripts/backfill_meilisearch.py --index users        # seconds
python scripts/backfill_meilisearch.py --index posts        # seconds
python scripts/backfill_meilisearch.py --limit 1000000      # the 1M sizing sample
python scripts/backfill_meilisearch.py                      # the full ~32.5M run
```

Record each of these — they are the whole point of the spike:

| Measurement | How |
|---|---|
| Index size after the 1M sample | `du -sh /var/lib/meili` → per-doc bytes → **extrapolate to size the real EBS volume** |
| Index size after the full run | `du -sh /var/lib/meili` — confirms the extrapolation |
| Peak RAM while indexing | `docker stats meili` — was 8GB actually needed? |
| **Latency at 4GB after downsizing** | the question that decides the monthly bill |
| p50/p95 for `taylor`, `love`, `kim petras detour`, `detor petrass` | against today's 16.8s / >30s |
| Latency with `distinct` on vs off | distinct isn't free; quantify it |

Per-doc size extrapolates from a sample. **Latency and RAM do not** — they depend on total
index size versus available RAM, so only the full index answers those.

### What actually limits the backfill (measured 2026-09-05)

Not Meilisearch. It accepted every batch in milliseconds throughout. The cost is entirely in
reading Postgres, and **RDS is a `db.t4g.micro`** — 2 vCPU, 1GB RAM, 3000 IOPS — so almost
nothing of a 27M-row table stays cached. Two findings, both measured, both large:

| Approach | Cost per 10k songs | Effective rate |
|---|---|---|
| Page rows, then load artist credits by id list | **64 s** | 157 docs/s → ~48 h |
| One LEFT JOIN over a contiguous id range | **~2 s** | ~5000 docs/s → ~1.5 h |

Scattered ids mean random lookups into a 32M-row junction table and then into `artists`;
with a 1GB cache nearly every one is a cold read. A range predicate turns the same work into
sequential scans of id-ordered pages — `EXPLAIN` reports `shared hit` only, no disk reads.
**Any bulk read of this catalog should go by id range, not by id list.**

For the same reason sharding uses contiguous id slices, not `id % shards`: the modulo is not
sargable, so each shard rescans the entire space. Four modulo shards measured **378 s per
batch each** against 35 s for a range — roughly 11x slower per shard rather than 4x faster
together.

Two other things worth knowing:
- **Keep `--batch` at 10000.** It is an id-window width, not a row count. At 50000 the range
  join sorts ~40k rows, which exceeds `work_mem` on a 1GB db.t4g.micro and spills to disk;
  with two shards spilling at once, per-window time grew 46s -> 90s -> 433s and the run
  effectively stalled. At 10000 each window takes 1.4-2s. The tell is Postgres connections
  sitting idle while Meilisearch's task queue is empty - neither end is busy, so the time is
  going into a sort on the database.
- **Two shards, not more.** The reads are already sequential, and the box is 2 vCPU with
  Meilisearch itself using a full core while indexing, so more processes buy contention.
- **Checkpoints are per (type, shard) and safe to keep across restarts.** Re-running a window
  is harmless because documents upsert on primary key, so a killed run resumes rather than
  starting over.

Sanity-check relevance, not just speed: `kim petras detour` must return that song first, and
`vogue` must put Madonna at the top. Note that dedup does **less** than it sounds — measured on
prod, of 40 rows titled "Vogue" only 3 are Madonna's; the other 37 are genuinely different
artists who each recorded a song by that name. Dedup collapses 40 → 37. **Ranking, not dedup,
is what puts Madonna first**, so if the ordering looks wrong the ranking rules are the thing to
look at.

## Spike results (full index, measured 2026-09-05)

Backfill completed in **91-99 min** across two shards. **32,526,027 catalog documents**,
exactly matching the row count, plus users and posts.

**Latency, warm** - against Postgres's >30s / 16.8s:

| Query | Meilisearch (warm) | First (cold) |
|---|---|---|
| `taylor` | 13-18 ms | 518 ms |
| `love` | 142-151 ms | **7.5 s** |
| `kim petras detour` | 16-25 ms | 402 ms |
| `detor petrass` (typo) | 13 ms | 481 ms |
| `nirvana` | 11-18 ms | 817 ms |

**Two corrections to the plan's estimates:**

1. **On-disk size is 60GB, not the ~32GB extrapolated from a 1M sample** - roughly 2x per
   document. Meilisearch's index does not scale linearly with document count. **80GB gp3 is
   therefore too tight**: it leaves 25% headroom on a catalog that grows every dump. Size the
   production volume at **120GB+**.
2. **The 4GB t4g.medium assumption is now doubtful.** At 60GB of index, 4GB of RAM is a 1:15
   ratio, below the 1:10 floor this plan was sized against. The cold-query numbers above are
   the warning: `love` took 7.5s on first touch even with 8GB and 3.7GB of page cache. On
   4GB, cold queries would be both slower and far more frequent. Re-measure on a t4g.medium
   before committing to it; **t4g.large (~$62/mo) may be the real floor**.

**Relevance is the open problem, and it is not a Meilisearch problem.** `kim petras detour`
returns the right album and song first. But `madonna vogue` returns mashups and karaoke
("Vogue Islands (Madonna vs. The xx)", "Workout Remix Factory") rather than Madonna's Vogue,
and `nirvana` returns songs *titled* "Nirvana" by other artists rather than the band. The
cause is that **`popularity_score` is zero on essentially every document** - the catalog has
75 reviews - so the tiebreaker that is supposed to separate equally-relevant hits does
nothing, and a track whose *title* contains both words outranks the canonical recording whose
artist match lives in a lower-weighted attribute.

The ranking rules are correct; the data has no signal to rank on. Before launch this needs a
popularity source that does not depend on reviews - release count per recording, artist
catalog size, or an external signal. Worth deciding deliberately, because search quality at
launch depends on it more than on any Meilisearch setting.

## 5. Wire the app

```bash
# In the AWS console, add to the musicrant/app secret:
#   MEILISEARCH_URL      http://<private-ip-or-dns>:7700
#   MEILISEARCH_API_KEY  <the search-only key from step 3>
```

Then **register new task definitions and roll the services**. Adding a secret is not enough on
its own: ECS injects only the keys a task definition lists, and `update-service
--force-new-deployment` keeps the existing revision. That gap silently disabled the signup
captcha and YouTube enrichment for weeks. `deploy.yml` now regenerates from Secrets Manager and
registers automatically, so a push is sufficient — provided
`infra/github-actions-policy.json` has been applied to the deploy role.

Use the **private** IP or DNS. The SG allows only the ECS task SG, so there is no public path,
and there should not be one.

## 6. Day-to-day

```bash
aws ec2 stop-instances  --instance-ids <id> --region eu-central-1   # ~$7-8/mo, index persists
aws ec2 start-instances --instance-ids <id> --region eu-central-1   # back in <1 min
```

The private IP changes on restart unless you attach an Elastic IP — if it does, update
`MEILISEARCH_URL` in Secrets Manager and roll the services.

**The index is rebuildable from Postgres.** Single-node Meilisearch has no HA or sharding,
which is acceptable pre-launch precisely because `backfill_meilisearch.py` can recreate it from
scratch. Treat the catalog index like the Redis caches.

One exception: the `users` and `posts` indexes hold personal data and user content, so they are
**not** just a cache. Deleting an account or a post must remove its documents — see the GDPR
note in the plan and `workers/account_tasks.py`, which already scrubs `search_text` in Postgres
on purge and must do the same here.
