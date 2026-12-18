#!/bin/bash
# Loads the bundled music dataset into ds_music, then gives `reader` read access only.
set -euo pipefail

# --single-transaction: either every row loads or none does (no half-loaded dataset).
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname ds_music \
     --single-transaction --quiet -f /datasets/music/music.sql

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname ds_music <<'SQL'
REVOKE CREATE ON SCHEMA public FROM PUBLIC;          -- Postgres 16 default; stated for clarity
GRANT CONNECT ON DATABASE ds_music TO reader;
GRANT USAGE ON SCHEMA public TO reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO reader;
SQL

echo "ds_music loaded: $(psql -tA -U "$POSTGRES_USER" -d ds_music -c \
  'select (select count(*) from listeners)+(select count(*) from artists)+(select count(*) from tracks)+(select count(*) from plays)') records"
