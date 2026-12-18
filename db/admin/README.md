# Admin scripts

Data-setup commands that run inside the `db` container, which has superuser access through its local socket. The backend never holds the superuser password.

- `add-batch.sh`: applies the demo batch (Phase 5)
- `attach-dataset.sh pagila`: loads the second dataset (Phase 8)
