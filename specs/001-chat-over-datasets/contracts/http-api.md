# HTTP API contract (backend, port 8000)

All JSON. Run-creation endpoints **require** the `Idempotency-Key` header.
Errors are `{"error": "<code>", "message": "<one sentence>"}`, except FastAPI's own body-validation errors (422 `{"detail": [...]}`).

## Runs
### `POST /api/runs`
Body: `{ "question": str, "dataset": str, "rule": obj|null, "origin": "web"|"cli"|"api", "conversation_id": uuid|null }`

Without `conversation_id` the run starts a new conversation and is its turn 1; `dataset` is then required. With `conversation_id` it is the conversation's next turn (D62): `dataset` may be left out (the conversation's is used) and `rule` must be null. The request hash leaves `conversation_id` out when it is absent.
- **202** `{run}`: created, status `queued`
- **200** `{run}`: same key and same body seen before; returns the original run (its result too, once finished)
- **422**: same key with a different body (`{"error":"idempotency_key_reused"}`), or validation failure
- **422**: `{"error":"unknown_dataset"}` when the dataset isn't attached
- **400**: missing, empty or over-200-character `Idempotency-Key` (`{"error":"missing_idempotency_key"}`)
- **404** `conversation_not_found`; **422** `dataset_mismatch` (a follow-up naming another dataset), **422** `rule_on_follow_up`
- **409** `{"error":"turn_in_progress","run_id":...}`: the conversation's last turn is `queued`, `running`, `waiting_for_model` or `needs_clarification`. A retry of the request that made that turn (same key, same body) gets **200** with its run instead: the key is checked first. Concurrent follow-ups on one conversation are handled one at a time (a row lock on the conversation), so at most one becomes the next turn.

### `POST /api/questions/{id}/runs`
Body: `{ "origin": "web"|"cli" }`. Same responses; each run starts its own conversation. Runs the saved question's current text, dataset and rule. **404** `question_not_found`. The request hash covers `{saved_question_id, origin}`, so a retry still matches if the question's text was edited in between.

### `GET /api/runs?limit=50&question_id=`
`{ runs: [run object] }`, newest first: each is the run object below (the answer's headline is `answer.headline`, a failure's text is `failure.message`), without the events.

### `GET /api/runs/{id}`
The full run: answer, rule_check, failure, and every event.

## Conversations (D62)
### `GET /api/conversations?limit=50`
`{ conversations: [{id, dataset, title, created_at, turns, last_activity, last_run}] }`, newest activity (the last turn's creation) first. `title` is the first question; `last_run` is the last turn as a run object, without events, so History can show its headline or failure.

### `GET /api/conversations/{id}`
`{id, dataset, title, created_at, runs: [run object + events]}`, turns in order. **404** `conversation_not_found`.

### `GET /api/runs/{id}/events` (SSE)
`text/event-stream`. Each message is `id: <seq>`, `event: <type>`, `data: <payload json>`.
- Honours the `Last-Event-ID` header and the `?after=` parameter, replaying later events from the database.
- Ends with `event: end` once the run is terminal or `needs_clarification`.
- When the backend is stopping (D59), a stream for a run that was in progress delivers the run's failure and `end`: the runs are marked failed first, and the stream reads once more before closing. A stream for a run that is still unfinished (queued) closes without `end`; the client reconnects with `Last-Event-ID` to the next backend and gets the rest.
- If both are given, `Last-Event-ID` wins (a reconnecting browser sends it but keeps its first URL). A non-numeric `Last-Event-ID` is **422** `{"error":"bad_last_event_id"}`; an unknown run is **404** `{"error":"run_not_found"}`. Both are answered before the stream opens.
- `end` carries `data: {"status": ...}` and no `id`. A `: ping` comment is sent after 15 s without a message. Built in step 4h (D47).

### `POST /api/runs/{id}/clarifications`
Body: `{ "field": "tracks.length", "meaning": "milliseconds" }` (`field` defaults to the one the model asked about). Built in T043 (D54).
- Stores the answer for the dataset (newest wins), adds a `tool` reply for every tool call of the paused reply, sets the run back to `queued` with `clarification_answered` and `status` events, and resumes the same run. **202** `{id, status: "queued"}`.
- **409** `not_waiting_for_clarification` if the run isn't in `needs_clarification` (so two answers at once resume it once: the run's row is locked).
- **422** if `meaning` is empty, or `field` isn't the one asked about (`wrong_field`). **404** `run_not_found`.

## Saved questions
- `POST /api/questions` `{text, dataset, rule|null}` → **201** `{question}` (built in T037, D53). No Idempotency-Key: the brief's retry guarantee is about runs, and the page disables Save while saving.
  - The text is trimmed; empty, or over 2,000 characters, is **422** (FastAPI validation).
  - An unknown dataset is **422** `{"error":"unknown_dataset","message"}`.
  - A rule the app can't check is **422** `{"error":"invalid_rule","message"}`. A playlist rule needs `type` "playlist", a non-empty `listener` handle, `window_days` a whole number ≥ 1, `min_minutes` and `max_minutes` numbers ≥ 0 with min ≤ max, and `unique_by` "artist" (the default).
- `GET /api/questions` → `{questions: [...]}`, each with its latest run summary `latest_run: {id, status, created_at, headline} | null`. Built in step 4i (D48).

## Datasets
- `GET /api/datasets` → `[{name, title, status, ambiguous_fields: [{field, reason, kind}], clarifications: [{field, meaning, answered_at}]}]`. It first refreshes the list from the MCP server's `list_datasets` (D60): a newly attached dataset is added as `ready` (title from the database comment, else its name), and one no longer listed becomes `missing`. If the MCP server can't be reached, the stored list is served. `ambiguous_fields` come from the schema the latest run read (empty until a run has read it; D54).
- `POST /api/runs` and `POST /api/questions` accept only a `ready` dataset (422 `unknown_dataset` otherwise); a name the table doesn't know triggers the same refresh first.
- The planned `POST /api/datasets/{name}/refresh` was dropped (D60): the attach command never contacts the backend, and the profile is built on a dataset's first run.

## Status
Built in Phase 2 (health): `GET /api/status` → `{ status: "ok"|"degraded", version, database: {ok, saved_questions | error}, mcp: {ok, url, tools | error}, model: {provider, id, api_key_configured}, limits: {max_model_calls, max_steps_per_run, max_tool_calls_per_reply, max_tokens_per_reply, resend_reasoning}, hint (only when no key is set) }`. Each check has a 3 s timeout; the API key itself never appears, only whether one is set.

Added in Phase 3 (built): `model_gate: {limit, in_flight, waiting, peak}` and `runs: {queued, running, waiting_for_model, needs_clarification}` (counts of unfinished runs).

## Run object
`tokens` is `{}` until the first model call returns.
```json
{ "id": "uuid", "status": "running", "origin": "cli", "question": "...", "dataset": "music",
  "saved_question_id": 1, "created_at": "...", "started_at": "...", "finished_at": null,
  "rule": null, "answer": null, "rule_check": null, "failure": null, "model_calls": 2,
  "tokens": {"prompt": 1840, "completion": 310, "cached": 512},
  "conversation_id": "uuid", "turn": 1 }
```
