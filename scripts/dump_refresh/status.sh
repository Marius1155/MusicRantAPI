#!/bin/bash
# Read-only status of a dump refresh: AWS state, then the box and the ledger. Takes about 90 s.
export AWS_PAGER="" AWS_DEFAULT_REGION=eu-central-1 AWS_DEFAULT_OUTPUT=text
HERE="$(cd "$(dirname "$0")" && pwd)"; ASG=musicrant-dumpsync
echo "now $(date -u +%FT%TZ)"
echo "== auto scaling group"
aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names $ASG \
  --query 'AutoScalingGroups[].[DesiredCapacity,Instances[0].InstanceId,Instances[0].InstanceType,Instances[0].AvailabilityZone,Instances[0].LifecycleState]'
echo "== box launches and losses"
aws autoscaling describe-scaling-activities --auto-scaling-group-name $ASG --max-items 12 \
  --query 'Activities[].[StartTime,StatusCode,Description]' 2>/dev/null | grep -v '^None'
echo "== app DB"
aws rds describe-db-instances --db-instance-identifier musicrant-app --query 'DBInstances[].[DBInstanceStatus,DBInstanceClass]'
S=$(python3 -c "import datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(minutes=30)).strftime('%Y-%m-%dT%H:%M:%SZ'))")
for m in CPUUtilization CPUCreditBalance CPUSurplusCreditsCharged FreeableMemory EBSByteBalance% EBSIOBalance%; do
  echo "$m $(aws cloudwatch get-metric-statistics --namespace AWS/RDS --metric-name "$m" \
    --dimensions Name=DBInstanceIdentifier,Value=musicrant-app --start-time "$S" --end-time "$(date -u +%FT%TZ)" \
    --period 1800 --statistics Average --query 'Datapoints[-1].Average')"
done
echo "== ECS services (worker and beat must be 0 during a run)"
aws ecs describe-services --cluster musicrant --services musicrant-api musicrant-worker musicrant-beat \
  --query 'services[].[serviceName,desiredCount,runningCount]'
echo "== box"
"$HERE/on_box.sh" 240 <<'R'
export HOME=/root PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000'
q() { psql "$(cat /root/appdb.conn)" -At -F ' ' -c "$1"; }
uptime -p; df -h /data | tail -1
ls /data/LOAD_DONE /data/DRAINING /data/DRAIN_FINISHED 2>/dev/null
echo "drainers running: $(pgrep -fc 'sync_from_dump.py --drain')"
echo "-- auto.log"; tail -8 /data/auto.log
echo "-- load.log"; grep '^==' /data/load.log 2>/dev/null | tail -2
echo "-- plan.log"; tail -4 /data/plan.log 2>/dev/null
echo "-- watchdog.log"; tail -4 /data/watchdog.log 2>/dev/null
echo "-- runs"
q "select id, status, planned_at, finished_at, candidate_high_water, notes from sync_runs order by id desc limit 2"
echo "-- latest run by kind and status"
q "select kind, status, count(*) from sync_items where run_id=(select max(id) from sync_runs) group by 1,2 order by 1,2"
echo "-- failures"
q "select count(*), left(split_part(last_error, E'\n', 1), 110) from sync_items where run_id=(select max(id) from sync_runs) and status='FAILED' group by 2 order by 1 desc limit 6"
if pgrep -f 'sync_from_dump.py --drain' >/dev/null; then
  D="select count(*) from sync_items where run_id=(select max(id) from sync_runs) and kind='RELEASE_GROUP' and status in ('DONE','FAILED')"
  A=$(q "$D"); T0=$(date +%s); sleep 60; B=$(q "$D"); T1=$(date +%s)
  [ -n "$A" ] && [ -n "$B" ] && echo "release groups/hour (short sample): $(( (B - A) * 3600 / (T1 - T0) ))"
fi
[ -f /data/reindex.log ] && { echo "-- reindex.log"; grep -v 'HTTP Request' /data/reindex.log | tail -3; }
exit 0
R
