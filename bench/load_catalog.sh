#!/usr/bin/env bash
# Build the local schema from migrations, drop the FTS indexes we don't need
# (the feed never searches the catalog), and load the extracted CSVs.
set -euo pipefail
cd "$(dirname "$0")"

LOCAL_ASYNC="postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench"
LOCAL="postgresql://bench:bench@localhost:5544/musicrant_bench"

echo ">> alembic upgrade head (build schema on local)"
( cd .. && DATABASE_URL="$LOCAL_ASYNC" MIRROR_DATABASE_URL="$LOCAL_ASYNC" .venv/bin/alembic upgrade head )

# header lines = exact column lists dumped (search_vector excluded, recomputed on load)
acols=$(head -1 data/artists.csv)
pcols=$(head -1 data/projects.csv)
scols=$(head -1 data/songs.csv)
pacols=$(head -1 data/project_artists.csv)
pscols=$(head -1 data/project_songs.csv)
sacols=$(head -1 data/song_artists.csv)

echo ">> dropping FTS/trgm GIN indexes on catalog (saves ~3GB, unused by feed)"
echo ">> loading CSVs"
psql "$LOCAL" -v ON_ERROR_STOP=1 <<SQL
SET session_replication_role = replica;   -- skip FK trigger checks during bulk load

DROP INDEX IF EXISTS ix_songs_search_vec, ix_songs_search_trgm,
                     ix_projects_search_vec, ix_projects_search_trgm,
                     ix_artists_search_vec, ix_artists_search_trgm;

\copy artists ($acols) FROM 'data/artists.csv' CSV HEADER
\copy projects ($pcols) FROM 'data/projects.csv' CSV HEADER
\copy songs ($scols) FROM 'data/songs.csv' CSV HEADER
\copy project_artists ($pacols) FROM 'data/project_artists.csv' CSV HEADER
\copy project_songs ($pscols) FROM 'data/project_songs.csv' CSV HEADER
\copy song_artists ($sacols) FROM 'data/song_artists.csv' CSV HEADER

ANALYZE;
SQL

echo ">> loaded row counts:"
psql "$LOCAL" -c "SELECT 'artists' t, count(*) FROM artists
                  UNION ALL SELECT 'projects', count(*) FROM projects
                  UNION ALL SELECT 'songs', count(*) FROM songs
                  UNION ALL SELECT 'project_artists', count(*) FROM project_artists
                  UNION ALL SELECT 'project_songs', count(*) FROM project_songs
                  UNION ALL SELECT 'song_artists', count(*) FROM song_artists;"
echo ">> local DB size:"
psql "$LOCAL" -c "SELECT pg_size_pretty(pg_database_size('musicrant_bench'));"