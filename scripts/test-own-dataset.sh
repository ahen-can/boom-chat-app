#!/bin/bash
# Attach the own-dataset fixture under a throwaway name, run backend/tests/test_own_dataset.py
# against it, then drop it (T048, D60). Run from the repo root with the stack up:
#
#     bash scripts/test-own-dataset.sh
set -uo pipefail
name=own_test_$(date +%s)
docker compose exec -T db bash /admin/attach-dataset.sh "$name" /datasets/fixtures/own-sample.sql --title "Own sample (test)" || exit 1
docker compose run -T --rm -e OWN_DATASET="$name" backend pytest -q -p no:cacheprovider tests/test_own_dataset.py "$@"
code=$?
docker compose exec -T db dropdb -U postgres "ds_$name"
exit $code
