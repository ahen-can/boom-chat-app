#!/bin/bash
# Attaches a PostgreSQL dataset from one or more .sql files (brief B3, D17):
#
#     docker compose exec db bash /admin/attach-dataset.sh <name> <file.sql>... [--title "Title"]
#     docker compose exec db bash /admin/attach-dataset.sh pagila      # the bundled sample
#
# Put your files in the repo's datasets/ folder: the db container sees it as /datasets
# (read-only). Plain SQL dumps work (pg_dump's default format, or --inserts).
#
# What it does:
#   1. checks the name: lower case letters, digits and _, starting with a letter, so the
#      database name ds_<name> needs no quoting; at most 60 characters, because Postgres
#      cuts identifiers at 63 bytes and ds_ takes 3 (D60)
#   2. refuses a name that already exists (exit 1, nothing changed)
#   3. creates the database ds_<name>, closed to everyone while it loads
#   4. loads all the files in ONE transaction; if anything fails, it drops the new
#      database again, so no half-loaded dataset is ever left (exit 1)
#   5. resets privileges, whatever the dump granted: everyone loses every grant on its
#      schemas and tables, and reader gets USAGE and SELECT only (Pagila, for one, grants
#      ALL on schema public to everyone)
#   6. stores the title as the database comment, then lets reader connect. Only now does
#      the MCP server list the dataset; the app adds it to its list the next time the
#      datasets are listed (D60).
#
# The files run as the database superuser, like any psql restore, so attach only dumps you
# trust. reader, which the model's tools use, never gets more than SELECT.
set -euo pipefail
PGUSER=${POSTGRES_USER:-postgres}  # the image default; Compose does not set it

usage() { echo "usage: attach-dataset.sh <name> <file.sql>... [--title \"Title\"]   (or: attach-dataset.sh pagila)" >&2; exit 1; }
[ $# -ge 1 ] || usage
name=$1; shift
title=""; files=()
while [ $# -gt 0 ]; do
  case $1 in
    --title) [ $# -ge 2 ] || usage; title=$2; shift 2 ;;
    *) files+=("$1"); shift ;;
  esac
done
if [ "$name" = pagila ] && [ ${#files[@]} = 0 ]; then
  files=(/datasets/pagila/pagila-schema.sql /datasets/pagila/pagila-data.sql)
  title=${title:-"DVD rental (Pagila sample)"}
fi
[ ${#files[@]} -ge 1 ] || usage

if ! [[ $name =~ ^[a-z][a-z0-9_]{0,59}$ ]]; then
  echo "'$name' is not a valid dataset name: use lower case letters, digits and _, starting with a letter, at most 60 characters." >&2
  exit 1
fi
for f in "${files[@]}"; do
  [ -r "$f" ] || { echo "Cannot read $f. Files go in the repo's datasets/ folder, which is /datasets here." >&2; exit 1; }
done
db=ds_$name
title=${title:-$name}

q() { psql -v ON_ERROR_STOP=1 -tA -U "$PGUSER" "$@"; }
if [ "$(q -d postgres -c "select count(*) from pg_database where datname = '$db'")" != 0 ]; then
  echo "A dataset called '$name' already exists ($db). Nothing changed." >&2
  exit 1
fi

# createdb fails if a second attach of the same name won the race, which is also a refusal.
createdb -U "$PGUSER" "$db" || { echo "Could not create $db. Nothing changed." >&2; exit 1; }
q -d postgres -c "REVOKE ALL ON DATABASE $db FROM PUBLIC" >/dev/null

load=()
for f in "${files[@]}"; do load+=(-f "$f"); done
if ! psql -v ON_ERROR_STOP=1 -q -U "$PGUSER" -d "$db" --single-transaction "${load[@]}" >/dev/null; then
  dropdb -U "$PGUSER" "$db"
  echo "Loading failed (see the error above), so $db was removed again. Nothing changed." >&2
  exit 1
fi

# One transaction: privileges reset in every schema the dump made, then reader may connect.
psql -v ON_ERROR_STOP=1 -q -U "$PGUSER" -d "$db" -v title="$title" <<SQL
BEGIN;
DO \$\$
DECLARE s text;
BEGIN
  FOR s IN SELECT nspname FROM pg_namespace
           WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') AND nspname NOT LIKE 'pg\_%'
  LOOP
    EXECUTE format('REVOKE ALL ON SCHEMA %I FROM PUBLIC, reader', s);
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM PUBLIC, reader', s);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM PUBLIC, reader', s);
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO reader', s);
    EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO reader', s);
  END LOOP;
END
\$\$;
COMMENT ON DATABASE $db IS :'title';
GRANT CONNECT ON DATABASE $db TO reader;
COMMIT;
SQL

tables=$(q -d "$db" -c "select count(*) from information_schema.tables where table_schema not in ('pg_catalog', 'information_schema') and table_type = 'BASE TABLE'")
echo "Attached '$name' ($db, \"$title\"): $tables tables. Reload the page to see it in the dataset list."
