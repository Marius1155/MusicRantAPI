#!/bin/bash
# Stage A on the spot box: schema, data, constraints/indexes, analyze. Logs to /data/load.log.
set -e
exec >> /data/load.log 2>&1
echo "== start $(date -u)"
P="psql -U postgres -v ON_ERROR_STOP=1"
$P -c "DROP DATABASE IF EXISTS musicbrainz_mirror" -c "CREATE DATABASE musicbrainz_mirror"
$P -c "DO \$\$BEGIN CREATE ROLE mb; EXCEPTION WHEN duplicate_object THEN NULL; END\$\$"
$P -d musicbrainz_mirror -c "CREATE SCHEMA musicbrainz AUTHORIZATION mb"
sed -E 's/^CREATE TABLE /CREATE UNLOGGED TABLE /' /data/pre.sql > /data/pre_unlogged.sql
$P -d musicbrainz_mirror -q -f /data/pre_unlogged.sql
echo "== schema done $(date -u)"
python3 /data/load_tables.py /data/dump/mbdump.tar.bz2 /data/dump/mbdump-derived.tar.bz2
echo "== data done $(date -u)"
# one statement per line: PKs first, then indexes; skip ones needing MB's own SQL functions
python3 - <<'PY'
import re
sql = open('/data/post.sql').read()
stmts = [s.strip() for s in re.split(r';\s*\n', sql) if s.strip()]
keep = []
for s in stmts:
    body = '\n'.join(l for l in s.splitlines() if not l.startswith('--')).strip()
    if not body or body.startswith('SET ') or body.startswith('SELECT pg_catalog'):
        continue
    if 'musicbrainz_unaccent' in body:
        continue
    keep.append(' '.join(body.split()) + ';')
pk = [s for s in keep if 'PRIMARY KEY' in s]
rest = [s for s in keep if 'PRIMARY KEY' not in s]
open('/data/post_pk.sql', 'w').write('\n'.join(pk) + '\n')
open('/data/post_idx.sql', 'w').write('\n'.join(rest) + '\n')
print(len(pk), 'pk', len(rest), 'other')
PY
# two at a time to use both cores
run() { psql -U postgres -d musicbrainz_mirror -v ON_ERROR_STOP=1 -q -c "SET maintenance_work_mem='1500MB'" -c "$1" || echo "FAILED: $1"; }
export -f run
tr '\n' '\0' < /data/post_pk.sql | xargs -0 -P2 -I{} bash -c 'run "$@"' _ {}
echo "== pks done $(date -u)"
tr '\n' '\0' < /data/post_idx.sql | xargs -0 -P2 -I{} bash -c 'run "$@"' _ {}
echo "== indexes done $(date -u)"
$P -d musicbrainz_mirror -c "ANALYZE"
echo "== analyze done $(date -u)"
touch /data/LOAD_DONE
