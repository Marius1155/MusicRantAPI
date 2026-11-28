# Serverless workloads (Lambda + RDS Proxy): ready, not deployed

Everything runs on Celery today (both switches below are off). The SAM stack in `sam/` gets
two pieces of work off the always-on containers when you want it (decided 2026-11-26: not
before launch; revisit with M1-M3 / M20 in `AUDIT_FINDINGS.md`).

| Switch (in `musicrant/app`) | Moves | Needs |
|---|---|---|
| `CRONS_VIA_EVENTBRIDGE=true` | the Beat container's job as the clock: EventBridge Scheduler -> **CronFunction**, which enqueues each Beat job for the workers exactly as Beat would | nothing new: no VPC, no DB, no NAT |
| `ENRICHMENT_VIA_LAMBDA=true` | the `enrichment` queue's work (Apple lookups, cover uploads, artist photos) -> **EnrichmentFunction**, triggered by the queue | the Lambda in private subnets **with NAT** (Apple, Cover Art Archive; fck-nat is fine). A pooler is optional: at `EnrichmentReservedConcurrency=5` it holds at most 5 connections; add PgBouncer/RDS Proxy only if you raise that a lot |

Why only these: `import` jobs run up to 11 min (Lambda stops at 15) and are memory-heavy;
`high_priority` is many tiny latency-sensitive jobs (a cold start adds 1-3 s to a push);
`normal` mixes long jobs and relies on Celery countdown retries (video finalize).

Both Lambdas read the same `musicrant/app` secret as ECS (`lambda/app_secret.py` puts it in
`MUSICRANT_APP_SECRET`, which `app/core/config.py` unpacks). The enrichment function's
`DATABASE_URL` is set on the function, pointing at the proxy, and overrides the secret's.

The cron schedules in `sam/template.yaml` are generated from `BEAT_JOBS`
(`app/workers/celery_app.py`): `python -m scripts.gen_sam_schedules`. `tests/test_serverless_ready.py`
fails if they differ, so a new Beat job can't be forgotten (the old hand-kept list had 5 of 11).

## RDS Proxy (optional; the template includes it)
A burst of Lambda invocations = a burst of new DB connections. With reserved concurrency 5
that's at most 5, so the function can connect to RDS directly (point `DatabaseUrl` at the DB
and drop the proxy resources); add the proxy (or PgBouncer) if the concurrency goes up a lot. `app/core/database.py` detects Lambda
(`AWS_LAMBDA_FUNCTION_NAME`) and uses `NullPool` + no asyncpg prepared statements.

## Turning on the crons (any time)
1. `sam build && sam deploy` (first time `--guided`; values in `sam/samconfig.toml`). The
   enrichment function and proxy deploy too but do nothing while `ENRICHMENT_VIA_LAMBDA` is off;
   to deploy only the crons, comment out the proxy and `EnrichmentFunction` first.
2. Set `CRONS_VIA_EVENTBRIDGE=true` in `musicrant/app`, then force a new deployment of the
   worker service (Beat now schedules nothing) and set the Beat service's desired count to 0.
3. Check the next `delete-pending-accounts` tick (every 15 min) in the worker logs.
Rollback: `CRONS_VIA_EVENTBRIDGE=false`, Beat back to 1, disable the schedules.

## Turning on enrichment (after M1-M3)
1. Private subnets with NAT; security groups: Lambda SG -> proxy SG (5432) -> RDS SG (5432);
   Lambda SG -> Valkey (6379). A `{username,password}` secret for the proxy (`DBSecretArn`).
2. Deploy; read the `DBProxyEndpoint` output; put it in `DatabaseUrl`; deploy again.
3. Set `ENRICHMENT_VIA_LAMBDA=true`, redeploy the API and workers (producers switch to raw JSON).
   Drain any Celery messages still on the enrichment queue first, or they reach the Lambda
   as undecodable and are dropped (they would simply be re-enqueued on the next view).
4. Tune `EnrichmentReservedConcurrency` to the Apple rate; add a DLQ (`maxReceiveCount`) to
   the enrichment queue, visibility timeout ~60 s.
Rollback: `ENRICHMENT_VIA_LAMBDA=false`, redeploy; an enrichment worker picks the queue up again.

## Behaviour notes
- Enrichment retries become SQS redelivery (`batchItemFailures`), `BatchSize: 1`.
- The Apple rate stays bounded by the Valkey token bucket plus reserved concurrency.

## GitHub Actions deploy permissions (`github-actions-policy.json`)

The deploy workflow regenerates the ECS task definitions from Secrets Manager, registers
them, and points each service at the new revision. It used to only call
`update-service --force-new-deployment`, which keeps the *existing* revision — and since ECS
injects only the secrets a task definition lists, any newly added secret never reached the
container. The app booted with it unset and nothing said so; that is how `YOUTUBE_API_KEY`
and both `HCAPTCHA_*` keys sat correct in Secrets Manager while missing from the running
tasks for weeks.

Registering needs more than the role originally had. Apply the policy after any change:

```
aws iam put-role-policy --role-name musicrant-github-actions --policy-name ecs-deploy \
  --policy-document file://infra/github-actions-policy.json
```

`iam:PassRole` is scoped to the two ECS roles with a `PassedToService` condition rather than
`Resource: "*"`, because PassRole is the one grant here that could otherwise be used to run a
task as an arbitrary role.
