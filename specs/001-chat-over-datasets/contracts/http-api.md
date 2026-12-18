# HTTP API contract (backend, port 8000)

All JSON. Run-creation endpoints **require** the `Idempotency-Key` header.

## Runs
### `POST /api/runs`
Body: `{ "question": str, "dataset": str, "rule": obj|null, "origin": "web"|"cli"|"api" }`
- **202** `{run}`: created, status `queued`
- **200** `{run}`: same key and same body seen before; returns the original run (its result too, once finished)
- **422**: same key with a different body (`{"error":"idempotency_key_reused"}`), or validation failure
- **400**: missing `Idempotency-Key`

### `POST /api/questions/{id}/runs`
Body: `{ "origin": "web"|"cli" }`. Same responses. Runs the saved question's current text, dataset and rule.

### `GET /api/runs?limit=50&question_id=`
`{ runs: [run summary] }`, newest first. Includes `status`, `created_at`, `finished_at`, `origin`, the answer headline or failure message.

### `GET /api/runs/{id}`
The full run: answer, rule_check, failure, and every event.

### `GET /api/runs/{id}/events` (SSE)
`text/event-stream`. Each message is `id: <seq>`, `event: <type>`, `data: <payload json>`.
- Honours the `Last-Event-ID` header and the `?after=` parameter, replaying later events from the database.
- Ends with `event: end` once the run is terminal or `needs_clarification`.

### `POST /api/runs/{id}/clarifications`
Body: `{ "field": "tracks.length", "meaning": "milliseconds" }`.
- Stores the answer for the dataset and resumes the run.
- **409** if the run isn't in `needs_clarification`.

## Saved questions
- `POST /api/questions` `{text, dataset, rule|null}` → **201** `{question}`
- `GET /api/questions` → `{questions: [...]}`, each with its latest run summary

## Datasets
- `GET /api/datasets` → `[{name, title, status, profile_summary, ambiguous_fields, clarifications}]`
- `POST /api/datasets/{name}/refresh` → rebuilds the profile (used by `attach-dataset`)

## Status
Built in Phase 2 (health): `GET /api/status` → `{ status: "ok"|"degraded", version, database: {ok, saved_questions | error}, mcp: {ok, url, tools | error}, model: {provider, id, api_key_configured}, limits: {max_model_calls, max_steps_per_run}, hint (only when no key is set) }`. Each check has a 3 s timeout; the API key itself never appears, only whether one is set.

Added in Phase 3 (once the gate and runs exist): `model_gate: {limit, in_flight, waiting, peak}` and `runs: {queued, running, waiting_for_model, needs_clarification}`.

## Run object (summary)
```json
{ "id": "uuid", "status": "running", "origin": "cli", "question": "...", "dataset": "music",
  "saved_question_id": 1, "created_at": "...", "started_at": "...", "finished_at": null,
  "answer": null, "rule_check": null, "failure": null, "model_calls": 2 }
```
