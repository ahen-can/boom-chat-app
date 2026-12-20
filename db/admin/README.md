# Admin scripts

Data-setup commands that run inside the `db` container, which has superuser access through its local socket. The backend never holds the superuser password.

- `add-batch.sh`: applies the demo batch once (Phase 5, D53)
- `test-add-batch.sh`: tests it on a throwaway copy of the data, never `ds_music`
- `attach-dataset.sh <name> <file.sql>... [--title "Title"]`: attaches a PostgreSQL dataset from SQL files in the repo's `datasets/` folder; `attach-dataset.sh pagila` loads the bundled sample (Phase 8, D17, D60)
- `test-attach-dataset.sh`: tests it on throwaway datasets (`attach_test_*`), never an existing one
