#!/bin/bash
# Adds the demo batch (datasets/music/add_batch.sql) to the music data, once:
#
#     docker compose exec db bash /admin/add-batch.sh
#
# The batch is the artist Wild Tides (id 251) with 6 tracks and 40 of Asha's plays in the
# last 2 days; datasets/music/DATASET.md says what it changes. Play times are relative to
# now(), so the batch is "recent" whenever it is applied.
#
# Refuses a second apply (exit 1). Two guards: the check for artist 251 below gives a clear
# message, and the batch's fixed primary keys make a second insert fail anyway, so even two
# applies at once can't add it twice. The file runs in one transaction (its own BEGIN and
# COMMIT, with ON_ERROR_STOP): all of it lands, or none.
#
# Runs as the superuser over the container's local socket; the backend never holds that
# password. TARGET_DB is for test-add-batch.sh, which uses a throwaway copy.
set -euo pipefail
DB=${TARGET_DB:-ds_music}
PGUSER=${POSTGRES_USER:-postgres}  # the image default; Compose does not set it

if [ "$(psql -tA -U "$PGUSER" -d "$DB" -c 'select count(*) from artists where id = 251')" != 0 ]; then
  echo "The demo batch is already applied to $DB (artist 251, Wild Tides, exists). Nothing changed." >&2
  exit 1
fi
psql -q -v ON_ERROR_STOP=1 -U "$PGUSER" -d "$DB" -f /datasets/music/add_batch.sql
echo "Demo batch applied to $DB: $(psql -tA -U "$PGUSER" -d "$DB" -c \
  "select count(*) from plays p join tracks t on t.id = p.track_id where t.artist_id = 251") Wild Tides plays added, with 25 other recent plays."
