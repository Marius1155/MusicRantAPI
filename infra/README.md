# Serverless workloads (Lambda + RDS Proxy)

Moves two categories of Celery work off always-on workers and onto Lambda:

| Was | Now |
|---|---|
| Celery Beat: purge accounts, artist similarity, comp expiry, trial reminders, global-hot refresh | **CronFunction** + EventBridge Scheduler |
| Celery `enrichment` worker pool: Apple lookups, cover uploads, artist photos | **EnrichmentFunction** triggered by the enrichment SQS queue |

Unchanged: the FastAPI app and the `import` / `normal` / `high_priority` Celery workers. `mb-replication-hourly` stays on Beat (import-category, can be long). The app keeps its **direct** DB connection; only the Lambdas use RDS Proxy.

## Why RDS Proxy
A burst of Lambda invocations = a burst of new DB connections, which can exhaust Postgres and take down the API too. RDS Proxy pools/multiplexes so N Lambdas share a few real connections. The code side is handled: `app/core/database.py` detects Lambda (`AWS_LAMBDA_FUNCTION_NAME`) and switches the engine to `NullPool` + disabled asyncpg prepared statements (a transaction-pooling proxy can't multiplex prepared statements; this avoids session pinning).

## One-time wiring you must do (values I can't know)
1. **DB credentials secret** — a Secrets Manager secret with `{"username","password"}` for the app DB. Pass its ARN as `DBSecretArn`.
2. **Security groups**
   - `DBProxySecurityGroupId`: allow inbound TCP 5432 from `LambdaSecurityGroupId`.
   - The **RDS instance's** SG: allow inbound TCP 5432 from `DBProxySecurityGroupId`.
   - `LambdaSecurityGroupId`: must be allowed into **Valkey/ElastiCache** (6379) too.
3. **Subnets** — private subnets **with NAT egress** (Lambdas call Apple/Cloudinary/FCM/Resend + SQS + Secrets over the internet). Or add VPC endpoints for SQS/Secrets.
4. **Remaining app env vars** — the template only sets the infra-critical vars. Add the same config your ECS task injects to each function's `Environment.Variables` (or wire a Secrets-Manager-to-env step): `SECRET_KEY`, `REDIS_URL`, `CLOUDINARY_*`, `APPLE_MUSIC_*`, email/`RESEND_*`, `FCM_*`. Without these the tasks run but can't do their work.

## Deploy
```bash
cd infra/sam
sam build                       # builds the container image from infra/lambda/Dockerfile
sam deploy --guided             # first time: fill params, save to samconfig.toml

# RDS Proxy endpoint only exists after the first deploy:
aws cloudformation describe-stacks --stack-name musicrant-serverless \
  --query "Stacks[0].Outputs[?OutputKey=='DBProxyEndpoint'].OutputValue" --output text

# Put that host into DatabaseUrl (postgresql+asyncpg://USER:PASS@<endpoint>:5432/musicrant)
# in samconfig.toml, then redeploy so the Lambdas point at the proxy:
sam deploy
```

## Behavior notes / differences from Celery
- **Enrichment retries**: Celery's `self.retry(countdown=2/30)` becomes SQS redelivery. Throttle/transient errors are returned as `batchItemFailures`, so the message reappears after the queue's **visibility timeout** (set it ~60s). For real backoff/poison handling, attach a DLQ with `maxReceiveCount` to the enrichment queue.
- **Apple rate cap**: enforced two ways now — the existing Valkey token bucket *inside* the task, plus `EnrichmentReservedConcurrency` (max parallel invocations). Tune the latter to your Apple QPS.
- **`BatchSize: 1`**: one message per invocation = clean retry semantics. Raise it if volume grows and you add per-record failure handling (the handler already reports per-item).
- **Producers**: the app now sends raw JSON to the enrichment queue (`app/core/sqs.py`), not Celery envelopes. The cron Lambda still *produces* push jobs to `high_priority` via Celery (that queue stays on workers), which is why Celery is still in the image.

## Rollback
Re-add the 5 schedules to `beat_schedule` in `app/workers/celery_app.py`, revert the `enqueue_*` producers to `.apply_async(... queue="enrichment")`, run an enrichment Celery worker again, and `sam delete`.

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
