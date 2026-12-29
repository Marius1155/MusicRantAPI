#!/bin/bash
# Launch-template user data for the self-healing spot box (see README). Fill these two in first.
BUCKET=s3://REPLACE-scratch-bucket
DUMP=REPLACE-dump-dir   # e.g. 20261216-002810, from fullexport/LATEST
export HOME=/root
# Safety net: the box deletes itself (shutdown behaviour = terminate) after 60h no matter what.
shutdown -h +3600
set -x
DEV=$(lsblk -dpno NAME,MODEL | grep -i "Instance Storage" | awk '{print $1}' | head -1)
mkfs.xfs -f $DEV && mkdir -p /data && mount -o noatime $DEV /data
dnf install -y postgresql16 postgresql16-server postgresql16-contrib bzip2 tar git >/var/log/dnf-setup.log 2>&1
mkdir -p /data/pg && chown postgres:postgres /data/pg
sudo -u postgres /usr/bin/initdb -D /data/pg --encoding=UTF8 --locale=C.UTF-8
cat >> /data/pg/postgresql.conf <<'CONF'
listen_addresses = 'localhost'
shared_buffers = 2GB
effective_cache_size = 6GB
maintenance_work_mem = 1GB
work_mem = 64MB
max_wal_size = 32GB
checkpoint_timeout = 30min
wal_level = minimal
max_wal_senders = 0
fsync = off
synchronous_commit = off
full_page_writes = off
max_connections = 200
max_parallel_maintenance_workers = 2
CONF
sudo -u postgres /usr/bin/pg_ctl -D /data/pg -l /data/pg/server.log start
mkdir -p /data/dump && cd /data/dump
aws s3 cp $BUCKET/box/download.sh /root/download.sh --quiet
nohup bash /root/download.sh $BUCKET $DUMP > download.log 2>&1 &
# python env
mkdir -p /opt/app && cd /opt/app
aws s3 cp $BUCKET/api.tgz . --quiet && tar xzf api.tgz
nohup bash -c "curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh && uv venv -p 3.12 /opt/venv && VIRTUAL_ENV=/opt/venv uv pip install -r requirements.txt; echo exit=\$? > /opt/app/setup.done" > /opt/app/setup.log 2>&1 &
cd /opt/app
aws secretsmanager get-secret-value --secret-id musicrant/app --region eu-central-1 --query SecretString --output text > /root/secret.json
python3 - <<'PY'
import json, re
d = json.load(open('/root/secret.json'))
env = dict(d)
old = d['MIRROR_DATABASE_URL']
env['MIRROR_DATABASE_URL'] = 'postgresql+asyncpg://postgres@localhost:5432/musicbrainz_mirror'
env['MEILISEARCH_URL'] = ''
env['SEARCH_INDEX_BACKLOG'] = '1'
with open('/root/app.env', 'w') as f:
    for k, v in env.items():
        f.write(f"export {k}={json.dumps(str(v))}\n")
m = re.match(r'postgresql\+asyncpg://([^:]+):([^@]+)@([^:/]+):(\d+)/(\w+)', old)
u, p, h, port, db = m.groups()
open('/root/.pgpass', 'w').write(f"{h}:{port}:{db}:{u}:{p}\n")
a = re.match(r'postgresql\+asyncpg://([^:]+):([^@]+)@([^:/]+):(\d+)/(\w+)', d['DATABASE_URL']).groups()
open('/root/.pgpass', 'a').write(f"{a[2]}:{a[3]}:{a[4]}:{a[0]}:{a[1]}\n")
open('/root/oldmirror.conn', 'w').write(f"host={h} port={port} dbname={db} user={u} sslmode=require")
open('/root/appdb.conn', 'w').write(f"host={a[2]} port={a[3]} dbname={a[4]} user={a[0]} sslmode=require")
PY
chmod 600 /root/.pgpass /root/app.env /root/secret.json; rm /root/secret.json
B=$BUCKET/box
aws s3 cp $B/tables.txt /data/tables.txt --quiet; aws s3 cp $B/pre.sql /data/pre.sql --quiet; aws s3 cp $B/post.sql /data/post.sql --quiet
aws s3 cp $B/drain.sh /root/drain.sh --quiet && chmod +x /root/drain.sh
ls -la /data/pre.sql /data/post.sql /root/app.env /root/appdb.conn | awk '{print $5, $9}'
echo "BUCKET=$BUCKET" > /root/bucket.env
cat > /root/auto.sh <<'X'
#!/bin/bash
source /root/bucket.env
# download -> load mirror -> verify -> wait for the app DB -> plan -> 3 drainers; logs to /data/auto.log
exec >> /data/auto.log 2>&1
for i in $(seq 1 4320); do [ -f /data/dump/download.done ] && break; sleep 10; done
cat /data/dump/download.done /data/dump/md5.ok
grep -q "exit=0" /data/dump/download.done && ! grep -q FAILED /data/dump/md5.ok || { echo "DOWNLOAD BAD"; exit 1; }
aws s3 cp $BUCKET/box/load_tables.py /data/ --quiet
aws s3 cp $BUCKET/box/load_mirror.sh /data/ --quiet
chmod +x /data/load_mirror.sh
/data/load_mirror.sh || { echo "LOAD FAILED"; exit 1; }
E=$(psql -U postgres -d musicbrainz_mirror -At -c "select count(*) from pg_stat_user_tables where schemaname='musicbrainz' and n_live_tup=0")
M=$(psql -U postgres -d musicbrainz_mirror -At -c "select max(last_updated) from musicbrainz.release_group")
echo "empty_tables=$E max_rg=$M $(date -u)"
[ "$E" = "0" ] || { echo "EMPTY TABLES, not draining"; exit 1; }
for i in $(seq 1 60); do [ -f /opt/app/setup.done ] && break; sleep 10; done; cat /opt/app/setup.done
# the app DB stays off until the mirror is ready, so it does not bill during a slow download
echo "MIRROR READY $(date -u)"
until timeout 20 psql "$(cat /root/appdb.conn)" -Atc "select 1" >/dev/null 2>&1; do sleep 30; done
aws s3 cp $BUCKET/box/plan.sh /root/plan.sh --quiet
bash /root/plan.sh; RC=$?
[ $RC = 3 ] && { touch /data/DRAIN_FINISHED; echo "NOTHING TO DRAIN $(date -u)"; exit 0; }
[ $RC = 0 ] || { echo "PLAN FAILED, not draining"; exit 1; }
echo "PLANNED $(date -u)"
# upload box/hold to review the plan before anything is applied; delete it to start the drain
while aws s3 ls $BUCKET/box/hold >/dev/null 2>&1; do sleep 30; done
psql "$(cat /root/appdb.conn)" -At -c "update sync_items set status='PENDING', claimed_at=null where run_id in (select id from sync_runs where status='DRAINING') and (status='IN_PROGRESS' or (status='FAILED' and last_error like 'ConnectionRefusedError%'))"
touch /data/DRAINING; bash /root/drain.sh 3 0; echo "DRAIN STARTED $(date -u)"
X
chmod +x /root/auto.sh; nohup /root/auto.sh >/dev/null 2>&1 &
aws s3 cp $BUCKET/box/watchdog.sh /root/watchdog.sh --quiet && chmod +x /root/watchdog.sh
dnf install -y cronie >/dev/null 2>&1; systemctl enable --now crond
echo "*/10 * * * * /root/watchdog.sh >> /data/watchdog.log 2>&1" | crontab -
