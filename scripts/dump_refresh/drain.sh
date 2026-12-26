#!/bin/bash
# usage: drain.sh <processes> <deadline-sec, 0 = until empty> [ticks]
source /root/app.env; cd /opt/app
N=$1; DL=$2; TK=$3
for i in $(seq 1 $N); do
  nohup env DRAIN_DEADLINE_SEC=$DL DRAIN_RG_BATCH=${BATCH:-20} DRAIN_ARTIST_BATCH=100 STALE_CLAIM_MINUTES=30 \
    /opt/venv/bin/python scripts/sync_from_dump.py --drain ${TK:+--ticks $TK} >> /data/drain.$i.log 2>&1 &
done
echo "started $N drainers"
