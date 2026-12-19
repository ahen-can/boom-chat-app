# Admin scripts

Data-setup commands that run inside the `db` container, which has superuser access through its local socket. The backend never holds the superuser password.

- `add-batch.sh`: applies the demo batch once (Phase 5, D53)
- `test-add-batch.sh`: tests it on a throwaway copy of the data, never `ds_music`
- `attach-dataset.sh pagila`: loads the second dataset (Phase 8)
