#!/usr/bin/env bash
# Pull a self-consistent catalog subset from PROD into local CSVs.
# Anchor = projects where id % MOD = 0 (~3.77M / 19 ≈ 198k projects), then the
# songs/artists/join rows those reference. Read-only on prod (plain SELECTs).
# Generated search_vector columns are excluded so the load can recompute them.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p data

MOD="${1:-19}"

# prod connection from the app's .env (strip the +asyncpg driver suffix)
SRC="$(grep -E '^DATABASE_URL=' ../.env | cut -d= -f2- | tr -d "\"'" | sed 's/+asyncpg//')"

# column list for a table, excluding generated columns (search_vector)
cols() {
  psql "$SRC" -At -c "SELECT string_agg(quote_ident(column_name), ',' ORDER BY ordinal_position)
                      FROM information_schema.columns
                      WHERE table_schema='public' AND table_name='$1' AND is_generated='NEVER';"
}

PS_PICK="SELECT song_id FROM project_songs WHERE project_id % $MOD = 0"

echo ">> projects.id % $MOD = 0"
C=$(cols projects)
psql "$SRC" -v ON_ERROR_STOP=1 -c \
  "\copy (SELECT $C FROM projects WHERE id % $MOD = 0) TO 'data/projects.csv' CSV HEADER"

echo ">> songs"
C=$(cols songs)
psql "$SRC" -v ON_ERROR_STOP=1 -c \
  "\copy (SELECT $C FROM songs WHERE id IN ($PS_PICK)) TO 'data/songs.csv' CSV HEADER"

echo ">> artists"
C=$(cols artists)
psql "$SRC" -v ON_ERROR_STOP=1 -c \
  "\copy (SELECT $C FROM artists WHERE id IN (
            SELECT artist_id FROM project_artists WHERE project_id % $MOD = 0
            UNION
            SELECT artist_id FROM song_artists WHERE song_id IN ($PS_PICK)
         )) TO 'data/artists.csv' CSV HEADER"

echo ">> project_artists"
psql "$SRC" -v ON_ERROR_STOP=1 -c \
  "\copy (SELECT * FROM project_artists WHERE project_id % $MOD = 0) TO 'data/project_artists.csv' CSV HEADER"

echo ">> project_songs"
psql "$SRC" -v ON_ERROR_STOP=1 -c \
  "\copy (SELECT * FROM project_songs WHERE project_id % $MOD = 0) TO 'data/project_songs.csv' CSV HEADER"

echo ">> song_artists"
psql "$SRC" -v ON_ERROR_STOP=1 -c \
  "\copy (SELECT * FROM song_artists WHERE song_id IN ($PS_PICK)) TO 'data/song_artists.csv' CSV HEADER"

echo
echo "Done. Row counts (incl. header):"
wc -l data/*.csv
echo
du -h data/*.csv