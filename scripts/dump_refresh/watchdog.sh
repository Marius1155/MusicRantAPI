#!/bin/bash
# cron, every 10 min: restart drainers if none run or none logged for 15 min. Logs /data/watchdog.log
export HOME=/root
[ -f /data/DRAINING ] || exit 0
[ -f /data/DRAIN_FINISHED ] && exit 0
R=$(pgrep -f "sync_from_dump.py --drain" | wc -l)
NEW=$(find /data -maxdepth 1 -name 'drain.*.log' -mmin -15 | wc -l)
if [ "$R" = "0" ]; then
  # drainers exit on their own when the ledger is empty
  C="$(cat /root/appdb.conn)"
  P=$(timeout 300 psql "$C" -At -c "select count(*) from sync_items where run_id in (select id from sync_runs where status='DRAINING') and status in ('PENDING','IN_PROGRESS')")
  [ "$P" = "0" ] && { touch /data/DRAIN_FINISHED; echo "$(date -u +%T) finished"; exit 0; }
fi
if [ "$R" = "0" ] || [ "$NEW" = "0" ]; then
  pkill -f "sync_from_dump.py --drain"; sleep 5
  C="$(cat /root/appdb.conn)"
  timeout 300 psql "$C" -At -c "update sync_items set status='PENDING', claimed_at=null where run_id in (select id from sync_runs where status='DRAINING') and (status='IN_PROGRESS' or (status='FAILED' and (last_error like 'ConnectionRefusedError%' or last_error like '%connection%' or last_error like '%ConnectionDoesNotExist%')))"
  bash /root/drain.sh 3 0
  echo "$(date -u +%T) restarted (running=$R, fresh logs=$NEW)"
else echo "$(date -u +%T) ok running=$R"; fi
