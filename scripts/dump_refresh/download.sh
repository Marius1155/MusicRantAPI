#!/bin/bash
# usage: download.sh <s3://bucket> <dump>    runs on the box: fetch and verify the dump into /data/dump.
# MetaBrainz can be as slow as 0.8 MB/s (~3 h) and spot boxes get reclaimed, so every new ~10% of the big
# file goes to the bucket as its own part, and a replacement box continues from the parts it finds.
# Writes download.done when the files are ready.
cd /data/dump || exit 1
U=https://data.metabrainz.org/pub/musicbrainz/data/fullexport/$2; S=$1/dump/$2
BIG=mbdump.tar.bz2; SMALL=mbdump-derived.tar.bz2
CHUNK=${CHUNK:-800000000}; SAVED=0
size() { [ -f $1 ] && wc -c < $1 | tr -d ' ' || echo 0; }
part() { printf '%s/%s.part-%03d' $S $BIG $1; }
finish() { echo "exit=$1" > download.done; echo "$2 $(date -u)"; exit $1; }
get() {
  for i in 1 2 3 4 5 6 7 8; do
    N=$(curl -sSfIL $U/$1 | tr -d '\r' | awk 'tolower($1)=="content-length:" {n=$2} END {print n}')
    [ -n "$N" ] && [ "$(size $1)" = "$N" ] && return 0
    curl -sSfLO -C - $U/$1 && return 0
    sleep ${RETRY_SEC:-15}
  done
  return 1
}
# upload the full parts not saved yet; with "last", the shorter final part too
checkpoint() {
  while :; do
    LEFT=$(( $(size $BIG) - SAVED * CHUNK ))
    [ $LEFT -ge $CHUNK ] || { [ "$1" = last ] && [ $LEFT -gt 0 ]; } || return 0
    tail -c +$((SAVED * CHUNK + 1)) $BIG | head -c $CHUNK > part.tmp
    aws s3 cp part.tmp $(part $SAVED) --quiet || { echo "checkpoint $SAVED failed, will retry"; return 1; }
    SAVED=$((SAVED + 1)); echo "checkpoint $SAVED saved $(date -u)"
  done
}

# continue from the parts an earlier box saved
: > $BIG
while aws s3 cp $(part $SAVED) part.tmp --quiet 2>/dev/null; do
  N=$(size part.tmp); cat part.tmp >> $BIG
  [ $N = $CHUNK ] || break   # the short final part; it is uploaded again below
  SAVED=$((SAVED + 1))
done
echo "restored $(size $BIG) bytes from the bucket"

get $BIG & P=$!
while kill -0 $P 2>/dev/null; do sleep ${TICK_SEC:-30}; checkpoint; done
wait $P || finish 1 "download failed"
get $SMALL && get MD5SUMS || finish 1 "download failed"
md5sum -c MD5SUMS --ignore-missing > md5.ok 2>&1 || finish 1 "checksum mismatch: delete $S before trying again"
for i in 1 2 3; do checkpoint last && break; sleep ${RETRY_SEC:-15}; done
rm -f part.tmp
finish 0 "download complete"
