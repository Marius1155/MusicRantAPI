#!/bin/bash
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
shared_buffers = 4GB
effective_cache_size = 12GB
maintenance_work_mem = 2GB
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
touch /data/READY
