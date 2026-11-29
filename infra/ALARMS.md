# Alarms (M22): the list to implement

Status: planned 2026-11-26, nothing created yet. Goal: a warning while something is trending
toward failure, a critical page when users are affected. To be written as CloudFormation
(`infra/cloudformation/alarms.yaml`) once AWS access is set up; tick each box when it exists.

## Delivery
| Severity | SNS topic | Goes to |
|---|---|---|
| **Critical** | `musicrant-alarms-critical` | **PagerDuty** (free plan; phone app push that can override silent mode) + **SMS** backup to Marius |
| **Warning** | `musicrant-alarms-warning` | email to marius-gabriel.budai@musicrant.app (+ Slack through AWS Chatbot, optional) |

Every critical alarm also notifies on recovery (OK). Never route these through the app's own
notifications: if the app or the region is what's broken, the alert would not arrive.
Opsgenie was considered: Atlassian ended its sale in 2025 and plans to shut it down in 2027
(check before relying on this), so PagerDuty instead. Better Stack is the alternative.

Conventions: `warn` / `crit` thresholds; periods are the metric period x evaluation periods;
"missing = breaching" means no data counts as a failure (used for heartbeats).

## 1. App database (RDS `musicrant-app`)
- [ ] CPUUtilization: warn > 70% for 15 min; crit > 90% for 5 min
- [ ] CPUCreditBalance (burstable t4g only): warn < 30% of max; crit < 10%
- [ ] FreeableMemory: warn < 20% of instance memory; crit < 10%
- [ ] SwapUsage: warn > 256 MB; crit > 1 GB
- [ ] FreeStorageSpace: warn < 20%; crit < 10% (storage autoscaling is also on)
- [ ] DatabaseConnections: warn > 70% of max_connections; crit > 90%
- [ ] ReadLatency / WriteLatency: warn > 20 ms avg for 10 min; crit > 100 ms
- [ ] DiskQueueDepth: warn > 10; crit > 50
- [ ] MaximumUsedTransactionIDs (wraparound): warn > 500,000,000; crit > 1,000,000,000
- [ ] RDS events (EventBridge -> critical topic): failover, reboot, backup failure, low storage,
      instance unavailable

## 2. MusicBrainz mirror (RDS)
- [ ] FreeStorageSpace: warn < 20%
- [ ] CPUUtilization: warn > 90% for 30 min (a sync running is normal; this is "stuck")
- [ ] RDS events: instance stopped / unavailable -> warning (rebuildable, not a page)

## 3. Valkey (ElastiCache Serverless)
- [ ] BytesUsedForCache / storage vs limit: warn > 70%; crit > 90%
- [ ] ElastiCacheProcessingUnits vs limit: warn > 70%; crit > 90%
- [ ] ThrottledCmds: warn > 0; crit > 100 per min for 5 min
- [ ] CurrConnections: warn at 2x the normal level (set after a week of data)

## 4. Load balancer + API
- [ ] HTTPCode_Target_5XX_Count / RequestCount: warn > 1% for 5 min; crit > 5%
- [ ] HTTPCode_ELB_5XX_Count: crit > 10 in 5 min (the ALB itself can't reach tasks)
- [ ] TargetResponseTime p95: warn > 1 s for 10 min; crit > 3 s
- [ ] HealthyHostCount: warn < 2 (the minimum); crit = 0
- [ ] RejectedConnectionCount: warn > 0
- [ ] HTTPCode_Target_4XX_Count: warn at 3x baseline (abuse or a broken app release)
- [ ] WebSocket connections (ActiveConnectionCount): warn on a 50% drop in 5 min

## 5. ECS services (api, each worker, beat)
- [ ] RunningTaskCount < desired for 5 min: warn; = 0 for the API: crit
- [ ] Task stopped with a non-zero exit, or 3 stops in 10 min (crash loop), EventBridge ECS
      "Task State Change": crit
- [ ] CPUUtilization > 80% for 15 min: warn
- [ ] MemoryUtilization > 80%: warn; > 95%: crit (about to be killed out of memory)
- [ ] Autoscaling at its maximum for 15 min: warn (raise the max)
- [ ] Deployment failed / rolled back (ECS deployment circuit breaker event): crit

## 6. Queues (SQS) and workers
- [ ] ApproximateAgeOfOldestMessage high_priority: warn > 1 min; crit > 5 min (pushes late)
- [ ] ApproximateAgeOfOldestMessage normal: warn > 5 min; crit > 30 min
- [ ] ApproximateAgeOfOldestMessage enrichment: warn > 30 min; crit > 2 h
- [ ] ApproximateAgeOfOldestMessage import: warn > 30 min; crit > 2 h (when no sync is running)
- [ ] Dead-letter queues, ApproximateNumberOfMessagesVisible: warn > 0

## 7. Cron heartbeat (log markers, already in the code)
Each scheduled job logs `CRON_OK job=<name>` when it finishes and `CRON_FAILED job=<name>`
when it raises (`app/workers/celery_app.py`), whether Beat or the cron Lambda started it.
One metric filter per job on `/ecs/musicrant`: pattern `"CRON_OK job=<name>"`, metric
`MusicRant/Cron` `<name>`, value 1. Alarm: Sum < 1 over the window, **missing = breaching**.

| Job | Runs | Alarm window |
|---|---|---|
| [ ] delete-pending-accounts | every 15 min | 1 h, crit |
| [ ] refresh-global-hot-posts | every 15 min | 1 h, warn |
| [ ] lift-expired-suspensions | every 30 min | 2 h, warn |
| [ ] drain-sync-ledger | every 5 min | 30 min, warn |
| [ ] prune-unverified-accounts | daily 03:15 | 26 h, warn |
| [ ] prune-refresh-tokens | daily 03:20 | 26 h, warn |
| [ ] purge-deleted-accounts | daily 03:30 | 26 h, warn |
| [ ] expire-comped-subscriptions | daily 03:45 | 26 h, warn |
| [ ] expire-lapsed-paid-subscriptions | daily 03:50 | 26 h, warn |
| [ ] refresh-artist-similarity | daily 04:00 | 26 h, warn |
| [ ] replay-failed-project-writes | daily 05:00 | 26 h, warn |
| [ ] notify-expiring-trials | daily 16:00 | 26 h, warn |

- [ ] Any `CRON_FAILED`: count > 0 in 15 min, warn
- [ ] All heartbeats silent at once is the "Beat (or the scheduler) is dead" case: the
      delete-pending-accounts alarm being critical covers it

## 8. Network (fck-nat)
- [ ] EC2 StatusCheckFailed: crit (outgoing calls stop: pushes, email, Apple, YouTube)
- [ ] NetworkOut / NetworkIn near the instance's baseline for 15 min: warn (move up a size)
- [ ] Auto-scaling group replaced the instance (event): warn

## 9. External services (log markers, already in the code where noted)
| Alarm | Metric filter pattern | Threshold |
|---|---|---|
| [ ] Push failure rate | `"PUSH_RESULT_FAILED"` and `"PUSH_RESULT_OK"` (metric math: failed / (failed + ok)) | warn > 10% for 15 min; crit > 50% |
| [ ] Pushes stopped | `"PUSH_RESULT_OK"` | warn: 0 for 2 h during 08:00-23:00 (after launch traffic) |
| [ ] Email send failures | `"EMAIL_SEND_FAILED"` | warn > 0 in 15 min; crit > 10 in 15 min (signup codes failing) |
| [ ] Email bounces | `"EMAIL_BOUNCED"` / `"EMAIL_SENT"` | warn > 5% per day |
| [ ] Spam complaints | `"EMAIL_COMPLAINED"` | warn > 0 |
| [ ] Apple rate limiting | `"AppleRateLimited"` / throttled log lines | warn sustained 30 min |
| [ ] Video moderation down | `"frame moderation failed"` | warn > 20 in 15 min (D13 also emails) |
| [ ] MediaConvert job errors | EventBridge MediaConvert "ERROR" state | warn > 0 |
| [ ] Unhandled errors | `"Traceback"` | warn > 10 in 5 min; crit > 100 in 5 min |
| [ ] Refresh-token reuse (D2) | `"refresh token reuse"` | warn > 0 |
| [ ] Realtime subscriber dropped | `"realtime subscriber failed"` | warn > 0 |
| [ ] YouTube quota | already notifies staff at 7,000 (D9) | none extra |

## 10. Search (Meilisearch EC2)
- [ ] StatusCheckFailed: crit (search stops)
- [ ] Disk used (CloudWatch agent): warn > 80%; crit > 90%
- [ ] Search errors in API logs (`"meilisearch"` + error): warn > 10 in 5 min

## 11. From outside AWS
- [ ] Uptime check on `https://api.musicrant.app/health` every 1 min (Route 53 health check
      ~$0.50/month, or UptimeRobot free): crit after 3 failures
- [ ] Uptime check on `https://media.musicrant.app` (a known image): warn after 3 failures
- [ ] Cloudflare notifications: origin error rate, DDoS events -> email
- [ ] Domain auto-renew on (musicrant.app); ACM certificates renew themselves

## 12. Money and security
- [ ] AWS Budgets: warn at 80% of the monthly budget; crit at 100%
- [ ] Cost Anomaly Detection: any anomaly > $10/day -> warn
- [ ] GuardDuty: severity >= 7 findings -> crit; medium -> warn
- [ ] CloudTrail (EventBridge): root account login -> crit; IAM policy or security-group
      changes -> warn
- [ ] Deploy failures: GitHub Actions emails (on by default)

## Also to set when creating these
- [ ] `/ecs/musicrant` log group retention: 30 days (default is never expire)
- [ ] Performance Insights on the app DB (free 7-day retention)
- [ ] Thresholds marked "baseline" are set after a week of real traffic

Rough cost: 60-80 alarms ~$6-8/month (first 10 free), ~15 log-filter metrics ~$4.50/month,
GuardDuty a few $/month at this size, uptime check $0-0.50.
