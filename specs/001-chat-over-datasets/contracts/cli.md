# CLI contract

Installed in the backend image. Invoked from the host as `docker compose exec backend <command>`. The command talks only to the HTTP API at `API_URL` (default `http://localhost:8000`).

| Command | Behaviour | Exit code |
|---|---|---|
| `run-question <id> [--no-follow]` | Generates one Idempotency-Key, sends `POST /api/questions/{id}/runs`, and retries with the **same key** (backoff, up to 5 tries) on connection errors. Then follows the SSE trace, printing one line per event, resuming with `Last-Event-ID` after a drop. Ends by printing the answer headline, the table or selections, the rule check and the run ID | 0 succeeded · 2 rule failed · 3 needs clarification · 1 failed |
| `list-runs [--limit N] [--question ID]` | Table of runs: time, origin, status, headline or failure | 0 |
| `show-run <run-id>` | Full answer, rule check, failure and trace | 0 / 1 if not found |
| `list-questions` | Saved questions with IDs and last run status | 0 |
| `attach-dataset pagila` | **Admin, runs in the `db` container** (`docker compose exec db /admin/attach-dataset.sh pagila`): creates `ds_pagila`, loads the vendored schema and data, grants `reader` SELECT. The backend picks the new dataset up the next time datasets are listed (it asks the MCP server, which lists `ds_*` databases). | 0 / 1 |
| `add-batch` | **Admin, runs in the `db` container** (`docker compose exec db /admin/add-batch.sh`): applies `datasets/music/add_batch.sql` to `ds_music` (fails if already applied) | 0 / 1 |

Admin commands live in `db/admin/` and run inside the `db` container, which already has superuser access through its local socket. The backend never holds the superuser password. They are data-setup tools, not part of the run path.
