# CLI contract

Installed in the backend image. Invoked from the host as `docker compose exec backend <command>`. The command talks only to the HTTP API at `API_URL` (default `http://localhost:8000`).

| Command | Behaviour | Exit code |
|---|---|---|
| `run-question <id> [--no-follow]` | Generates one Idempotency-Key, sends `POST /api/questions/{id}/runs`, and retries with the **same key** (waits of 0.5, 1, 2 and 4 s: 5 tries in all, D53) on connection errors and 5xx answers. Then follows the SSE trace, printing one line per event, resuming with `Last-Event-ID` after a drop. Ends by printing the answer headline, the table or selections, the rule check and the run ID | 0 succeeded · 2 rule failed · 3 needs clarification (prints "Open the app and answer: <question>" and the run's page link) · 1 failed |
| `list-runs [--limit N] [--question ID]` | Table of runs: time (UTC), origin, status, headline or failure | 0 |
| `show-run <run-id>` | The conversation and turn (D62), then the full answer, rule check, failure and trace | 0 / 1 if not found |
| `list-questions` | Saved questions with IDs and last run status | 0 |
| `attach-dataset <name> <file.sql>... [--title "Title"]` (or `attach-dataset pagila`) | **Admin, runs in the `db` container** (`docker compose exec db /admin/attach-dataset.sh <name> /datasets/<dir>/<file>.sql`; files go in the repo's `datasets/` folder, which is mounted read-only). Validates the name (`^[a-z][a-z0-9_]{0,59}$`: Postgres cuts identifiers at 63 bytes and `ds_` takes 3), refuses an existing `ds_<name>`, creates it closed to everyone, loads all files in one transaction (dropping the new database again on failure), resets privileges in every schema (everyone loses all grants; `reader` gets USAGE and SELECT), stores the title as the database comment, and grants `reader` CONNECT last. `pagila` is a shortcut for the vendored Pagila files. The backend adds the dataset the next time datasets are listed (D60). | 0 / 1 |
| `add-batch` | **Admin, runs in the `db` container** (`docker compose exec db /admin/add-batch.sh`): applies `datasets/music/add_batch.sql` to `ds_music` (refuses with exit 1 if already applied; built in T040, tested by `/admin/test-add-batch.sh` on a throwaway copy) | 0 / 1 |

Admin commands live in `db/admin/` and run inside the `db` container, which already has superuser access through its local socket. The backend never holds the superuser password. They are data-setup tools, not part of the run path.
