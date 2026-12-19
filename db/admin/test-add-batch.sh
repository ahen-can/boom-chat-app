#!/bin/bash
# Test for add-batch.sh, run in the db container against a THROWAWAY copy of the music data
# (database ds_batch_test, dropped at the end), so the real ds_music is never touched:
#
#     docker compose exec db bash /admin/test-add-batch.sh
#
# Checks: the first apply adds exactly what DATASET.md says (1 artist, 6 tracks, 40 plays;
# the persona's 30-day artists grow by one, Wild Tides; it tops the last 2 days with 15
# plays), and a second apply is refused with exit 1 and changes nothing.
set -uo pipefail
POSTGRES_USER=${POSTGRES_USER:-postgres}  # the image default; Compose does not set it
DB=ds_batch_test
SCRIPT=${SCRIPT:-/admin/add-batch.sh}  # tests can point this at a broken copy
q() { psql -tA -U "$POSTGRES_USER" -d "$DB" -c "$1"; }
fail() { echo "FAIL: $*"; dropdb -U "$POSTGRES_USER" --if-exists "$DB"; exit 1; }
COUNTS="select (select count(*) from artists)||' '||(select count(*) from tracks)||' '||(select count(*) from plays)"
WINDOW="select count(distinct t.artist_id) from plays p join tracks t on t.id = p.track_id
         where p.listener_id = 1 and p.played_at >= now() - interval '30 days'"
TOP2="select a.name||' '||count(*) from plays p join tracks t on t.id = p.track_id join artists a on a.id = t.artist_id
       where p.listener_id = 1 and p.played_at >= now() - interval '2 days'
       group by a.name order by count(*) desc, a.name limit 1"

dropdb -U "$POSTGRES_USER" --if-exists "$DB"
createdb -U "$POSTGRES_USER" "$DB" || fail "could not create $DB"
psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$DB" -f /datasets/music/music.sql >/dev/null \
  || fail "could not load music.sql"
before=$(q "$COUNTS"); window_before=$(q "$WINDOW")

TARGET_DB=$DB bash "$SCRIPT" || fail "first apply exited $?"
after=$(q "$COUNTS"); window_after=$(q "$WINDOW"); top=$(q "$TOP2")
read -r a0 t0 p0 <<<"$before"; read -r a1 t1 p1 <<<"$after"
[ "$((a1 - a0)) $((t1 - t0)) $((p1 - p0))" = "1 6 40" ] || fail "added $((a1 - a0)) artists, $((t1 - t0)) tracks, $((p1 - p0)) plays; expected 1 6 40"
[ "$((window_after - window_before))" = 1 ] || fail "30-day artists went $window_before -> $window_after; expected +1"
[ "$top" = "Wild Tides 15" ] || fail "top artist of the last 2 days is '$top'; expected 'Wild Tides 15'"

out=$(TARGET_DB=$DB bash "$SCRIPT" 2>&1); code=$?
[ "$code" = 1 ] || fail "second apply exited $code; expected 1"
echo "$out" | grep -q "already applied" || fail "second apply said: $out"
[ "$(q "$COUNTS")" = "$after" ] || fail "second apply changed the data"

dropdb -U "$POSTGRES_USER" "$DB"
echo "PASS: batch adds 1 artist, 6 tracks, 40 plays; 30-day artists $window_before -> $window_after; top of last 2 days: $top; re-apply refused"
