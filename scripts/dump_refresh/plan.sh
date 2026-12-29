#!/bin/bash
# Plan a sync run from the loaded mirror, unless one is already open (a replacement box resumes it).
# Exit: 0 = a run is open, 3 = this dump is already applied, 1 = could not plan. Logs to /data/plan.log.
source /root/app.env; cd /opt/app
open_runs() {
  timeout 60 psql "$(cat /root/appdb.conn)" -At -v ON_ERROR_STOP=1 \
    -c "select count(*) from sync_runs where status='DRAINING'"
}
for i in $(seq 1 ${PLAN_TRIES:-5}); do
  [ "$i" = 1 ] || sleep ${PLAN_RETRY_SEC:-60}
  N=$(open_runs) || { echo "plan: app DB not reachable (try $i)"; continue; }
  [ "$N" = 0 ] || { echo "plan: run already open, resuming"; exit 0; }
  echo "== try $i $(date -u)" >> /data/plan.log
  OUT=$(/opt/venv/bin/python scripts/sync_from_dump.py --plan 2>&1); RC=$?
  echo "$OUT" >> /data/plan.log
  [ $RC = 0 ] && { echo "$OUT" | grep planned: ; exit 0; }
  case "$OUT" in
    *"mirror is not newer"*) echo "plan: dump already applied"; exit 3;;
    *"holds the lock"*|*"still draining"*) ;;
    *"not planning:"*) echo "$OUT" | grep "not planning:"; exit 1;;  # a guard refused, retrying won't help
  esac
  echo "plan: failed (try $i): $(echo "$OUT" | tail -1)"
done
exit 1
