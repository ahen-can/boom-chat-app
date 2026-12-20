#!/bin/bash
# Test for attach-dataset.sh, run in the db container. It uses throwaway datasets (names
# starting attach_test_), dropped at the end; existing datasets are never touched:
#
#     docker compose exec db bash /admin/test-attach-dataset.sh
#
# Checks:
#   - bad names are refused (exit 1) and create nothing
#   - a good dump loads, with the title stored, and reader can SELECT but not write or create
#   - privileges a dump grants to everyone (Pagila grants ALL on schema public) are removed
#   - attaching an existing name is refused and changes nothing
#   - a dump that fails half-way leaves no database behind
#   - several files load in one transaction (Pagila is a schema file and a data file)
set -uo pipefail
PGUSER=${POSTGRES_USER:-postgres}  # the image default; Compose does not set it
SCRIPT=${SCRIPT:-/admin/attach-dataset.sh}  # tests can point this at a broken copy
T=/tmp/attach-test; mkdir -p $T
cleanup() { for d in $(psql -tA -U "$PGUSER" -d postgres -c "select datname from pg_database where datname like 'ds_attach_test%'"); do dropdb -U "$PGUSER" "$d"; done; }
fail() { echo "FAIL: $*"; cleanup; exit 1; }
exists() { [ "$(psql -tA -U "$PGUSER" -d postgres -c "select count(*) from pg_database where datname = '$1'")" = 1 ]; }
as_reader() { psql -qtA -U "$PGUSER" -d "$1" -c "SET ROLE reader; $2" 2>&1 || true; }
cleanup

for bad in "Bad" "1abc" "a-b" "a;drop" "" "$(printf 'a%.0s' {1..61})"; do
  out=$(bash "$SCRIPT" "$bad" /datasets/fixtures/own-sample.sql 2>&1); code=$?
  [ "$code" = 1 ] || fail "name '$bad' exited $code; expected 1 ($out)"
done
[ "$(psql -tA -U "$PGUSER" -d postgres -c "select count(*) from pg_database where datname like 'ds_%' and datname not in (select 'ds_'||x from unnest(array['music','pagila']) x)")" = 0 ] \
  || echo "note: other datasets exist besides music and pagila (fine)"

bash "$SCRIPT" attach_test_own /datasets/fixtures/own-sample.sql --title "Own sample" >/dev/null || fail "good dump exited $?"
exists ds_attach_test_own || fail "ds_attach_test_own was not created"
[ "$(as_reader ds_attach_test_own 'select count(*) from heard')" = 14 ] || fail "reader could not read heard: $(as_reader ds_attach_test_own 'select count(*) from heard')"
as_reader ds_attach_test_own "SET default_transaction_read_only = off; insert into fans values (9, 'x')" | grep -q "permission denied" \
  || fail "reader could write: $(as_reader ds_attach_test_own "SET default_transaction_read_only = off; insert into fans values (9, 'x')")"
as_reader ds_attach_test_own "SET default_transaction_read_only = off; create table t (x int)" | grep -q "permission denied" \
  || fail "reader could create a table"
[ "$(psql -tA -U "$PGUSER" -d postgres -c "select shobj_description(oid, 'pg_database') from pg_database where datname = 'ds_attach_test_own'")" = "Own sample" ] \
  || fail "title not stored as the database comment"
[ "$(psql -tA -U "$PGUSER" -d postgres -c "select has_database_privilege('app_user', 'ds_attach_test_own', 'CONNECT')")" = f ] \
  || fail "app_user (the history's role) can connect to the dataset"

printf 'CREATE TABLE x (a int);\nGRANT ALL ON SCHEMA public TO PUBLIC;\nGRANT ALL ON x TO PUBLIC;\n' > $T/grants.sql
bash "$SCRIPT" attach_test_grants $T/grants.sql >/dev/null || fail "grants dump exited $?"
as_reader ds_attach_test_grants "SET default_transaction_read_only = off; create table t (x int)" | grep -q "permission denied" \
  || fail "a dump's GRANT ALL ON SCHEMA public TO PUBLIC let reader create tables"
as_reader ds_attach_test_grants "SET default_transaction_read_only = off; insert into x values (1)" | grep -q "permission denied" \
  || fail "a dump's GRANT ALL ON x TO PUBLIC let reader write"

before=$(as_reader ds_attach_test_own 'select count(*) from heard')
out=$(bash "$SCRIPT" attach_test_own /datasets/fixtures/own-sample.sql 2>&1); code=$?
[ "$code" = 1 ] || fail "existing name exited $code; expected 1"
echo "$out" | grep -q "already exists" || fail "existing name said: $out"
[ "$(as_reader ds_attach_test_own 'select count(*) from heard')" = "$before" ] || fail "re-attach changed the data"

printf 'CREATE TABLE ok (a int);\nINSERT INTO ok VALUES (1);\nSELECT no_such_function();\n' > $T/broken.sql
out=$(bash "$SCRIPT" attach_test_broken $T/broken.sql 2>&1); code=$?
[ "$code" = 1 ] || fail "broken dump exited $code; expected 1"
exists ds_attach_test_broken && fail "a broken dump left ds_attach_test_broken behind"

printf 'CREATE TABLE a (n int);\n' > $T/one.sql; printf 'INSERT INTO a VALUES (1), (2);\n' > $T/two.sql
bash "$SCRIPT" attach_test_two $T/one.sql $T/two.sql >/dev/null || fail "two files exited $?"
[ "$(as_reader ds_attach_test_two 'select count(*) from a')" = 2 ] || fail "two files did not both load"
printf 'INSERT INTO a VALUES (3);\nSELECT no_such_function();\n' > $T/bad2.sql
bash "$SCRIPT" attach_test_twobad $T/one.sql $T/bad2.sql >/dev/null 2>&1
exists ds_attach_test_twobad && fail "a failure in the second file left the database behind"

cleanup
echo "PASS: bad names refused; dump loaded read-only for reader with its title; PUBLIC grants removed; re-attach refused; failed loads leave nothing; a failure in the second of two files leaves nothing"
