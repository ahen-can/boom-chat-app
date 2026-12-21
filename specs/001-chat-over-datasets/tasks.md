---
description: "Task list for 001-chat-over-datasets"
---

# Tasks: Chat over datasets with saved, re-runnable questions

**Input**: `specs/001-chat-over-datasets/` (plan.md, spec.md, research.md, data-model.md, contracts/)

**Tests**: Required. The constitution (Principle V) and the brief demand credit-free tests for the rule, duplicate requests and the concurrency limit, written before the code they cover.

**Format**: `[ID] [P?] [Story] Description`.
- [P] = can run in parallel (different files, no dependency).
- Paths follow plan.md: `backend/app/…`, `mcp/…`, `db/…`, `datasets/…`.

## Phase 1: Setup

- [x] T001 Create the repo layout from plan.md; add `.env.example` (`SARVAM_API_KEY`, `MODEL_ID=deepseekv4.1-flash-1017`, `MAX_MODEL_CALLS=2`, `POSTGRES_PASSWORD`, `READER_PASSWORD`, `APP_DB_PASSWORD`) and extend `.gitignore`
- [x] T002 [P] Bring the music dataset built in the research phase (generator, SQL files, rule checker, notes) into `datasets/music/` (generate.py, music.sql, add_batch.sql, check_feasible.py, DATASET.md)
- [x] T003 [P] Vendor Pagila v3.1.0 (`pagila-schema.sql`, `pagila-data.sql`, `LICENSE.txt`, `SOURCE.md` with commit fef9675 and checksums) into `datasets/pagila/`
- [x] T004 [P] `backend/pyproject.toml` (fastapi, uvicorn, httpx, psycopg[binary,pool], mcp, pytest, pytest-asyncio) with console scripts for the CLI commands; `backend/Dockerfile` (python:3.13-slim + postgresql-client)
- [x] T005 [P] `mcp/pyproject.toml` (mcp, psycopg[binary], sqlglot) and `mcp/Dockerfile`
- [x] T006 `docker-compose.yml`:
  - `db` (postgres:16, volume, healthcheck, `db/init` mounted, `datasets/` mounted read-only)
  - `mcp` (depends on db healthy)
  - `backend` (depends on db and mcp; port 8000; env from `.env`)

## Phase 2: Foundational (blocks every story)

- [x] T007 `db/init/00-roles-and-dbs.sh`: create databases `app` and `ds_music`, role `app_user` (owns `app`), role `reader` (LOGIN, no other privileges)
- [x] T008 `db/init/10-music.sh`: load `music.sql` into `ds_music` in one transaction; grant `reader` CONNECT and SELECT on all tables; revoke CREATE on public
- [x] T009 [P] `mcp/sqlguard.py`: sqlglot single-SELECT validator; `mcp/tests/test_sqlguard.py` (INSERT, `;` chaining, CTE with DML, comments → rejected; SELECT/WITH/UNION → allowed)
- [x] T010 `mcp/server.py`: MCP server (`MCPServer`, the SDK 2.x name for what 1.x called FastMCP) with `list_datasets`, `list_tables`, `describe_table`, `run_query` per contracts/mcp-tools.md (READ ONLY transaction, 5 s timeout, 200-row cap, errors with credentials stripped)
- [x] T011 [P] `mcp/tests/test_readonly.py` (needs db): a write via `run_query` fails even if the guard is bypassed (the role has no rights); `pg_sleep(10)` times out
- [x] T012 `backend/app/config.py` (settings from env) and `backend/app/db.py` (async pool; applies `schema.sql` idempotently at startup)
- [x] T013 `backend/app/schema.sql` per data-model.md (datasets, dataset_profiles, clarifications, saved_questions, runs with a UNIQUE idempotency_key, run_events); seed dataset `music` and saved question #1 (the playlist question with its rule)
- [x] T014 [P] `backend/app/redact.py` and `backend/tests/test_redaction.py` (a planted key, a DSN and `password=` are masked; the real `SARVAM_API_KEY` value is masked)
- [x] T015 [P] `backend/app/messages.py` failure catalogue (research R9) and `backend/tests/test_messages.py` (every type states what happened, whether an answer was produced, and the next step)
- [x] T016 `backend/app/agent/model.py`:
  - the `Model` protocol (`complete(messages, tools) -> reply`)
  - `SarvamModel` (httpx; `api-subscription-key`; one attempt per call; classifies 429/5xx/timeouts as retryable and 400/401/402/403/404 as not; maps errors to catalogue types; flags raw tool-call text)
  - `agent/retry.py`: `call_model()` with full-jitter backoff, holding an in-flight slot only during an attempt (D21, D22)
- [x] T017 `backend/tests/fakes.py`:
  - `FakeModel` (scripted replies, an optional `asyncio.Event` gate per call, `in_flight`/`peak` counters)
  - `FakeTools` (canned tool results)
- [x] T018 `backend/app/main.py`: FastAPI app, lifespan (pool, schema), `/api/status`, static mount at `/`. The recovery hook is not wired yet: it arrives with T045 (Phase 7), when there is something to recover

**Checkpoint**: `docker compose up` starts all three services; `/api/status` answers; MCP `run_query` works as `reader` and rejects writes.

**Checkpoint verified 2026-12-18** on a fresh clone of commit 23f1e6f, from an empty volume: one command started all three services in 22 s; `ds_music loaded: 7810 records` printed once and not again on restart; `/api/status` reported database and MCP ok (4 tools) and went `degraded` when MCP was stopped; with a key set it reported `api_key_configured: true` and the key appeared 0 times in the response and the logs; backend 80 tests and MCP 45 tests passed; `try_tools.py` listed the tools and had a DELETE refused; the `reader` locks held. Wording fixed during the audit: T010 (MCPServer), T018 (recovery hook moves to T045), contracts/http-api.md Status (health fields now, gate and run counts in Phase 3).

## Phase 3: User Story 3, reliable under retries and load (P1) 🎯 graded first

**Goal**: idempotent run creation and a model-call limit, proven with credit-free tests.

**Independent test**: `docker compose run --rm backend pytest tests/test_idempotency.py tests/test_concurrency.py`

### Tests first (must fail before implementation)
- [x] T019 [P] [US3] `backend/tests/test_idempotency.py` (written 2026-12-18; fails as expected until T021–T025). Also checks the model is called once per key, and that the guarantee survives a restart:
  - two concurrent `POST /api/runs` with the same key → one run, both 200/202 with the same id
  - a retry after completion → same run, with its answer
  - same key, different body → 422
  - a new key for the same saved question → a new run
  - missing key → 400
- [x] T020 [P] [US3] `backend/tests/test_concurrency.py` (written 2026-12-18; fails as expected until T021–T025). Checks the gate's counters and FakeModel's own counters, and that the 3 queued runs log `waiting_for_model`. With `MAX_MODEL_CALLS=2` and `FakeModel` gated:
  - submit 5 distinct runs → `GET /api/runs` lists all 5 in non-terminal states
  - `gate.in_flight == 2` and `waiting == 3`
  - release one call → within 1 s a third call starts
  - release all → 5 succeeded and `peak == 2` throughout
  - also: changing `MAX_MODEL_CALLS=3` → peak 3

### Implementation
- [x] T021 [US3] `backend/app/agent/gate.py`: `ModelGate` (semaphore plus `in_flight`/`waiting`/`peak`, async context manager, records a `waiting_for_model` event when it has to wait) (done 2026-12-18; tested alone in `tests/test_gate.py`. The `waiting_for_model` status and event are written by callbacks the executor supplies (T024), so the gate has no database code)
- [x] T022 [US3] `backend/app/runs/service.py`: `create_run()` with the request hash, `INSERT … ON CONFLICT (idempotency_key) DO NOTHING RETURNING`, fetch-existing, 422 on hash mismatch; enqueue on create (done 2026-12-18; tested in `tests/test_run_service.py`. Starting the run is the route's job, after the transaction commits (T025))
- [x] T023 [US3] `backend/app/runs/events.py`: `append_event()` (redact → insert with the next seq in the same transaction) (done 2026-12-18; the run's row is locked while numbering, so simultaneous writers never share a number; tested in `tests/test_events.py`)
- [x] T024 [US3] `backend/app/runs/executor.py`: asyncio task per run; status transitions per the data-model state machine; every model call wrapped in `ModelGate` (done 2026-12-18. Runs are claimed with `UPDATE … WHERE status = 'queued'`, so none runs twice. Phase 3 thinks in one model call that must end in `submit_answer`; Phase 4 (T032) replaces that middle with the real loop)
- [x] T025 [US3] `backend/app/api/runs.py`: `POST /api/runs`, `POST /api/questions/{id}/runs`, `GET /api/runs`, `GET /api/runs/{id}` per contracts/http-api.md; dependency injection so tests can supply FakeModel and FakeTools (done 2026-12-18. Also `unknown_dataset` (422), 404s for unknown questions and runs, and every error as `{error, message}`)

**Checkpoint**: T019 and T020 pass.

**Checkpoint verified 2026-12-18**: all 108 backend tests pass. The two graded files passed 25 rounds in a row, and 10 more with four CPU-burning processes running. Making the executor bypass the gate fails both limit tests (5 calls in flight). Checked live with curl: a repeat request gets 200, a missing key 400, and a run with no API key fails with the catalogue message.

## Phase 4: User Story 1, grounded, rule-checked answer with live trace (P1) MVP

**Goal**: ask a question, watch the trace, get an answer-first, rule-checked result.

**Independent test**: `pytest tests/test_rule.py tests/test_loop.py`, then the quickstart step 2 with the real model (its clarification part needs Phase 6; until then the model reads the unit from sample values, as in T035).

### Tests first
- [x] T026 [P] [US1] `backend/tests/test_rule.py` (graded): `check_playlist` with (written 2026-12-19: 25 tests. They fail on a placeholder until T029 ports the function, and pass against the original in `check_feasible.py`; D37)
  - a valid set
  - 27:59 and 30:01 (out), 28:00 and 30:00 (in, inclusive)
  - a duplicate artist
  - a track played 31 days ago only
  - a track never played by the listener
  - a duration in seconds vs ms
  - **renamed fields** via the mapping
- [x] T027 [P] [US1] `backend/tests/test_loop.py` (FakeModel): (written 2026-12-19: 30 tests, failing on a placeholder until T032; 35 since steps 4d and 4e. Also covers the rule check after a valid answer, tool errors sent back to the model, the answer schema, a configurable step cap, and `ask_user_clarification` stopping the run. The loop gets the model, tools, trace and rule check as arguments, so these tests need no database)
  - parallel tool calls each get a `tool` message
  - model narration recorded as `model_note`
  - an invalid `submit_answer` is sent back once
  - the step cap → `step_limit` failure
  - raw tool-call text → failed step
  - `reasoning_content` kept within the run: sent back on later calls when `RESEND_REASONING` is on (the default, D40), stored but not sent when it's off
  - a reply cut off by `max_tokens` (`finish_reason: "length"`, no text and no tool call) is never taken as an answer. Found in the Phase 2 laptop check: with `max_tokens=64` the model spent every token on its reasoning and returned `content: None`, billed, with no error
- [x] T028 [P] [US1] `backend/tests/test_sse.py`: events stream in order; reconnecting with `Last-Event-ID` replays only the missed events; the stream ends at a terminal state (written 2026-12-19: 11 tests, failing with 404 before the endpoint existed. Also: the header wins over `?after=`, a bad Last-Event-ID is a 422, secrets arrive redacted, and a forced-timing test where the run finishes between the stream's two reads)

### Implementation
- [x] T029 [US1] `backend/app/rules/playlist.py` (port the research-phase pure `check_playlist`) and `backend/app/rules/verify.py` (builds a quoted-identifier verification query from `field_mapping`, runs it through MCP `run_query`, returns `{passed, violations, data}`) (done 2026-12-19. `check_playlist` copied word for word, 25 rule tests pass, four deliberate breaks each caught. `verify_playlist` takes the listener, window and limits from the rule and the clock from the database (D38, D39); 25 tests in `test_verify.py`, two of them on the real dataset; six deliberate breaks each caught. Wired into the loop in T032)
- [x] T030 [US1] `backend/app/agent/tools.py`: MCP client (streamable HTTP) that lists the MCP tools and converts them to Chat Completions `tools`; local `submit_answer` and `ask_user_clarification` schemas per contracts/answer-schema.md (done 2026-12-19. One MCP session per run; `tools_unavailable` if it can't open (D43). 10 tests in `test_tools.py` against the real mcp container, including a write refused by the guard, the rule check through the real client, and the loop with real tools and a fake model)
- [x] T031 [US1] `backend/app/agent/prompts.py`: a stable system prompt with: (done 2026-12-19, D44. The rule's numbers go in the user message so the system prompt stays cacheable; the ambiguity flags and stored clarifications are inputs, filled in by T042 and T043. 16 tests in `test_prompts.py`, one against the real music schema)
  - role and scope (decline off-topic)
  - **PostgreSQL 16 dialect**
  - use only tool results
  - answer-first and units
  - plain-writing style rules
  - end with `submit_answer`
  - the dataset schema summary, ambiguous fields and stored clarifications
- [x] T032 [US1] `backend/app/agent/loop.py`: the hand-written loop (gate → model → record narration → run every tool call → append results → repeat ≤ 16 step (12 until D57)s), with validation of the `submit_answer` payload, then the rule check, then the terminal status (done 2026-12-19. Step 4d: `run_loop` built, its tests in `test_loop.py` pass (35 now), six deliberate breaks each caught; `MAX_STEPS` and `RESEND_REASONING` (D40) are settings. Step 4e: a cap of 8 tool calls per reply (D42) and `tool_error_unrecovered` (D43). Step 4g: the executor's `_think()` opens the run's MCP session, reads the schema, builds the prompts and runs the loop; a session or schema that can't be read fails the run as `tools_unavailable` before any model call. 11 tests in `test_executor.py`, one on the production path with the real MCP server and rule check; seven deliberate breaks each caught; the graded idempotency and concurrency tests pass 30 runs out of 30. A status change and its trace event are now written in one transaction (D45))
- [x] T033 [US1] `backend/app/api/events.py`: SSE endpoint per contract (replay from the database, poll every 250 ms, `end` event) (done 2026-12-19, D47: FastAPI's built-in SSE (`fastapi.sse`), which also sends a keep-alive ping after 15 s of silence. Reads the status before the events, so `end` never comes before the last event. Six deliberate breaks each caught; the order break only by the forced-timing test)
- [x] T034 [US1] `backend/app/static/` (index.html, app.js, styles.css): (done 2026-12-19, D48. Logic in `view.js`, plain functions tested with `node --test backend/tests/js/*.test.mjs` (18 tests, Node 22+, nothing to install); six deliberate breaks each caught. Checked in headless Chromium against a demo app with a scripted model, the real MCP server and the real rule check (committed later as `backend/demo/scripted.py`, D52): finished, comparison, live and phone-width views; a planted `<img onerror>` label stayed text. No browser test is committed. Also shows "the model is thinking" while a model call is in flight, and saved questions with a Run button)
  - dataset picker and question box (Run disabled while pending; one key per click; retry with the same key on network error)
  - answer panel: headline first, then the table with units or the selections with reasons, then the rule-check badge
  - live trace panel: one row per tool call with inputs, status, short result or error
- [x] T035 [US1] Real-model smoke check (manual, a few rupees): the playlist question end to end; record the result in `docs/research/deepseek-on-sarvam.md` (done 2026-12-19: two runs, both passed the rule check; with reasoning resent 5 steps, 20 s, ₹0.52; without, 10 steps, 34 s, ₹0.55, one reply cut off. Results in `docs/research/deepseek-on-sarvam.md`; `max_tokens` flagged as D49)

**Checkpoint**: MVP. A question in the client produces a rule-checked answer with a live trace.

**Checkpoint audited 2026-12-19** (after T035): backend 259 tests, MCP 45, page logic 18 (`node --test`); two real-model runs passed the rule check. Fixed in the audit: two unused imports; `/api/status` now reports all five run limits; the data model's event list and payloads, the HTTP contract (the two read endpoints, status limits) and the quickstart (what needs later phases) brought in line with the code; six traceability rows that claimed less than the code; D50 records reasons for three limits that had none. FR-034 follow-up (D51, **user**'s choice): Node is now in the backend image and `test_page_logic.py` runs the page tests, so `docker compose run --rm backend pytest` covers everything (260 tests, one of which runs the 18 page tests).

## Phase 5: User Story 2, save and re-run from the client and the CLI (P1)

**Independent test**: quickstart step 3.

- [x] T036 [P] [US2] `backend/tests/test_cli.py`:
  - `run-question` reuses one key across a simulated connection drop (one run created)
  - exit codes per contracts/cli.md
  - resumes the trace after a drop
- [x] T037 [US2] `backend/app/api/questions.py`: `POST`/`GET /api/questions` (rule validation) (`GET /api/questions`, with each question's latest run, was brought forward on 2026-12-19 for the page (D48); `POST` remains)
- [x] T038 [US2] `backend/app/cli.py`: `run-question`, `list-runs`, `show-run`, `list-questions` (httpx; same-key retry with backoff; SSE follow with `Last-Event-ID`)
- [x] T039 [US2] Client: Save button, saved-questions list with Run, history list (time, origin, status, headline or failure) and the run detail view with its stored trace
- [x] T040 [US2] `db/admin/add-batch.sh` (runs in the `db` container; applies `add_batch.sql` once; refuses re-apply)

Built 2026-12-19 (D53): 11 CLI tests (`test_cli.py`) and 13 save tests (`test_questions.py`), written first and seen failing; 4 history-row page tests; the batch test `db/admin/test-add-batch.sh`. Deliberate breaks caught: 8 of 8 in the CLI and save code, 2 of 2 in the batch script. Seeded question 2 for the demo's guaranteed difference. Checked in a browser and a terminal against the scripted demo.

**Phase 5 checkpoint (2026-12-19):** the S2 demo rehearsed with the real model, ₹0.63 for 3 runs (`docs/research/deepseek-on-sarvam.md`). The batch is now applied to this machine's `ds_music`. Audit: traceability rows B7, B14, B20 and C1 still said "comes with T038/T039/T040"; fixed. `DATASET.md` claimed the runner-up has 6 plays after the batch, which is only true on a fresh load (play times are relative to load time); corrected.

## Phase 6: User Story 4, clarification (P2)

- [x] T041 [P] [US4] `backend/tests/test_clarification.py` (FakeModel):
  - an `ask_user_clarification` call → `needs_clarification`, holds no gate slot
  - posting an answer → stored and resumed
  - the next run's prompt includes it
  - a CLI-origin run ends with exit code 3 and the message
- [x] T042 [US4] Discovery profile and ambiguity flags in `backend/app/datasets/profile.py` (fingerprint, flag rules from research R8); `GET /api/datasets`, `POST /api/datasets/{name}/refresh` (not built: moved to T048, then dropped by D60)
- [x] T043 [US4] Clarification endpoint and resume logic (restore `messages`, append the tool result, re-enqueue); client prompt UI with options. Also: once a stored clarification gives a column's unit, the rule check must use it in place of the model's `duration_unit` (today `verify.py` takes the unit from the model's `field_mapping`, a value rather than a name; found 2026-12-19). Notes from the Phase 4 review (2026-12-19): (1) when the model calls `ask_user_clarification`, the loop stops at once, so the stored conversation ends with tool calls that have no `tool` reply (the clarification itself, and any other calls in that same reply). Resuming must add a reply for each first, or the API may reject the conversation; test it. (2) The loop gives one correction per kind of broken reply per run (`corrected` in `loop.py`), so the same kind twice fails the run, however far apart. Resumed runs are longer: consider counting per streak instead. (3) A rule check that crashes is labelled `succeeded_rule_failed`, with the violation "the rule check could not run"; a separate status would read more clearly, but touches the data model, contract and page

Built 2026-12-19 (D54): 24 flag-rule tests (`test_profile.py`) and 11 flow tests (`test_clarification.py`), written first; 2 page tests; the CLI's exit-3 message. Deliberate breaks caught: 9 of 9. The concurrent-answer test passed 30 of 30 with the row lock and failed 10 of 10 without it. Checked in a browser against the scripted demo (the form, the click, the resumed run). The T043 notes: (1) every unanswered tool call gets a reply before resuming, tested; (2) a resumed run gets a fresh correction allowance (decision 1a); (3) a crashed rule check keeps its label, left out on purpose (decision 2a). `POST /api/datasets/{name}/refresh` moved to T048.

**Phase 6 checkpoint (2026-12-19):** the real model at first asked nothing (it read the unit from samples); D55 makes flagged units compulsory to ask about. Re-check: it asked about `tracks.length` on its first call, the answer from the page resumed the run, and the rule check passed (₹0.90, 11 of 12 steps). ₹1.34 for the phase.

## Phase 7: User Story 6, trustworthy history across restarts (P2)

- [x] T044 [P] [US6] `backend/tests/test_recovery.py`:
  - `running`/`waiting_for_model` → failed `interrupted_by_restart`
  - `queued` → re-queued
  - `needs_clarification` → unchanged
  - no model call made during recovery
- [x] T045 [US6] `backend/app/runs/recovery.py`, wired into the lifespan
- [x] T046 [US6] The client and CLI show catalogue messages as headlines and technical detail only in the trace

Built 2026-12-20 (D58): 6 recovery tests written first (3 failed before the code; the other 3 check what must stay true), a CLI and a page test for T046. Breaks caught: 6 of 6. Recovery tests 20/20 rounds. Real restart check (run 26a021bb, ₹0.27): the CLI and the page both showed the restart message, and the new process made no call. But the old one did: open live streams held the stop for Docker's full 10 s, and the run made 5 more calls after the stop signal, so the message's "no second paid call" was untrue in exactly this case.

Fixed 2026-12-20 (D59, raised by the **user** in review): `app.serve.AppServer` stops the runs as soon as uvicorn begins to stop, marks them failed, and the live streams close; the message was corrected. `tests/test_shutdown.py` serves the app in a subprocess, sends SIGTERM during a run and checks that it exits in under 2 s (measured 0.22 to 0.32 s) and that no model call starts after the signal. Breaks caught: 7 of 7 (one only after the fake model's calls were made shorter than the exit time). 20/20 rounds. A browser check across a stop and start found two page faults (a run's `error` event read as a lost connection; the final read not retried during a restart), fixed with tests. Real restarts: 5983463c (₹0.06, 2.3 s), 0a132860 (₹0.01, 1.9 s) and 4b165a57 (₹0.04, 2.4 s, page and CLI both showed the result).

## Phase 8: User Story 5, attach another dataset, including your own (P2)

- [x] T047 [US5] `db/admin/attach-dataset.sh <name> <file.sql>`, with `pagila` as a shortcut (runs in the `db` container: validate the name, refuse an existing dataset, create `ds_<name>`, load in one transaction and drop the database on failure, grant `reader` SELECT); the backend registers it on its next dataset listing and builds the profile
- [x] T048 [P] [US5] `backend/tests/test_own_dataset.py` (db): a small fixture dump with unfamiliar names (`performer`, `dur`, `heard_on`) attached through `attach-dataset.sh` → listed by `list_datasets`, `dur` flagged ambiguous, and the rule check passes using the model's field mapping only; invalid and existing names are refused (`GET /api/datasets` with name, title and status was brought forward on 2026-12-19 for the page (D48), read from the `datasets` table)
Built 2026-12-20 (D60): `attach-dataset.sh` with `test-attach-dataset.sh` written first (bad names, read-only reader, a dump's PUBLIC grants removed, re-attach refused, failed loads leave nothing; breaks caught 7 of 7, one only through a syntax error until retried with a valid pattern; the explicit existence check only improves the message, as `createdb` refuses anyway). The app's list follows the MCP server's `list_datasets` (5 tests first, 3 failed before the code). T048 through `scripts/test-own-dataset.sh`: listed with its title, the rule check passes on `song`/`dur`/`heard_on` from the mapping alone, and fails with the wrong unit. Pagila attached for real: 29 tables and views, 19 flags. D61 (the **user** chose the changes): partitions hidden, views not flagged, `dur`/`len` added, profiles rewritten when flags change; tests first (each failed before its code); the fixture gained a view and a partitioned table. Pagila now lists 22 tables and views with 8 flags (3 compulsory). Found on the way: a race where a stopping server's stream closed with the failure but without `end` (1 in 30 runs); fixed with one more read, 60/60.
- [x] T049 [US5] Real-model check on Pagila (the comparison question → labeled table with units)

Real check 2026-12-20 (run 04c68b44, 3 model calls, ₹0.14): "Which 3 film categories earned the most rental revenue?" The model asked about `payment.amount` on its first call (D55, D61); "US dollars" was clicked on the page; it queried `payment` (not its partitions) and answered Sports $5,314.21, Sci-Fi $4,756.98, Animation $4,656.30 in a table labelled USD, matching a direct query. Noted for later: the dataset menu doesn't follow the run being shown; USD values aren't padded to 2 decimals.

## Follow-up questions in a chat thread (D62)

Added 2026-12-20, after rereading the original brief: it says "chat app" three times, and the build so far answers single questions. Comes before Phase 9 so the demo and the write-up show it.

- [x] T059 Conversations and turns: `conversations` table, `conversation_id` and `turn` on runs (runs from before get a one-turn conversation on start), `POST /api/runs` with `conversation_id`, 409 `turn_in_progress` while the last turn is unfinished (a same-key retry is checked first), 422 `dataset_mismatch` and `rule_on_follow_up`, `GET /api/conversations` and `GET /api/conversations/{id}`, `show-run` names the conversation and turn. (Done 2026-12-20: 16 tests in `test_conversations.py` and 1 in `test_cli.py`, written first and seen failing for the right reason (no `conversation_id`, no routes). The conversation tests ran 30 times in a row with no failure. Deliberate breaks caught 9 of 9: no row lock (caught 10 of 10 runs), the 409 checked before the retry, a clarification not blocking, a conversation row written for a retried request (the test that caught it was added after reading the code: an empty conversation wouldn't show in the list), the dataset not checked, a rule allowed, no migration of old runs, the list ordered by creation, only `running` blocking. The live database's 14 runs each became a one-turn conversation.)
- [x] T060 Context for follow-ups: the last 10 turns (question, then headline, notes, selection labels and at most 20 table rows, or "no answer" with the failure message) as text inside the new turn's user message, with a note that numbers were true when each turn ran; the system prompt unchanged. Follow-ups not rule-checked; `submit_answer` gains `standalone_question` for turns after the first. (Done 2026-12-20: `earlier_turns()` and `user_message(..., earlier)` in `agent/prompts.py`, `Executor._earlier_turns()`. 16 tests in `test_follow_ups.py`, written first; with empty stubs 12 failed and 4 passed as expected, since they guard what already held (the limits, a first turn's message unchanged, the answer stored whole, no rule on a follow-up). Deliberate breaks caught 12 of 12. One, turns sent newest first, was caught only after an order check was added to the 12-turn test, found by rereading. Worst case measured: 10 turns with 20-row tables, about 2,700 tokens.)
- [x] T061 Page: the thread (question, answer card, foldable trace per turn), the input at the bottom, disabled while the last turn is unfinished, "New chat", the dataset menu only on a new chat, History by conversation, `#run=` links opening their turn in the thread, Save on a follow-up prefilled with its standalone question. (Done 2026-12-20: the logic in `view.js` (`parseHash`, `composerState`, `sendsOnKey`, `sendError`, `savePrefill`, `ruleNote`, `turnLabel`, `traceOpen`, `conversationRow`), 13 Node tests written first and seen failing on stubs; `app.js` rewritten around the thread; `GET /api/conversations` now returns the last turn as a run object (test changed first). The scripted demo gained a follow-up, and `test_demo.py` checks its answer against the data. Deliberate breaks caught 9 of 9; one (Save ignoring the turn number) only after a test case found by rereading was added. Browser check on the scripted demo at 1366 and 390 px: an old `#run=` link opened its thread at that turn; Save on turn 2 started from the standalone question; a chat waiting for a clarification disabled Send with its reason; answering it resumed the run; Enter sent follow-ups, which showed "not rule-checked" under a rule-checked first turn. Found in the browser: the new turn stayed off screen, so the page now scrolls to it.)
- [x] T062 Real check: a 3-turn conversation on the page, with cost; restart during a turn. (Done 2026-12-20: first a credit-free test, a restart during a follow-up (`test_follow_ups.py`): it passed at once, since recovery treats every run alike, so it was proven by breaking `fail_interrupted`, which left the chat stuck on 409; 20 of 20 passes on the real code. Then conversation 83d49c03 on the page with the real model: 3 turns understood in context and checked against direct queries, a real restart during turn 4 (failed in 0.28 s, no call after the stop), and turn 5 answering after it. About ₹0.64. One wrong sentence in turn 3's notes, unflagged because follow-ups aren't rule-checked. Details in `docs/research/deepseek-on-sarvam.md`.)

## Phase 9: User Story 7 and polish

- [x] T050 (Port part done, D63: `APP_PORT`, `APP_HOST`; the rest done in T051.) README: prerequisites, one-command start, client URL, run a saved question (`docker compose exec backend run-question 1`), run the tests, attach-dataset, add-batch, troubleshooting
- [x] T051 Fresh-clone check in a clean directory, following only the README; fix every guess. (Done 2026-12-20 with a fake key, on APP_PORT=8090, from a clone of 9d57cb5 into a folder with another name, so Compose made a separate project. Everything the README lists worked: start, page, status, 7,810 rows, list-questions, run-question (the fake key failed with the documented 403 message and exit 1), list-runs, all five test commands (377 + 45 + both scripts + 5), add-batch and its refusal, attaching Pagila (4 s), the scripted demo (6 runs). A no-cache build took 68 s and a first start on an empty volume 17 s. Fixed: no clone step; the demo said four runs, not six; no troubleshooting section; the demo's port opened to the network; build timing stated. Real-key run by the user on 2026-12-21: the same steps from a new clone on APP_PORT=8090, the clarification link pointed at 8090, the batch changed the answer; the copy was removed afterwards.)
- [x] T052 `docs/design-decisions.md`: one page answering the brief's questions (cut down from the design bank). (Done 2026-12-21, 680 words, after D64, so the answer to "could a second paid call occur?" is "only if the user runs it again". Trade-off: runs in the backend process, not a durable queue. Left out: rule checks on follow-ups.)
- [x] T053 `docs/research/deepseek-on-sarvam.md`: the probe findings and scripts (findings copied in 2026-12-19, with the T035 results; scripts added 2026-12-21 in `docs/research/probes/` after a full read: the key comes from the environment, nothing private; the raw replies stay out)
- [ ] T054 Demo script plus 2–3 minute recording: save and run in the client → add-batch → CLI run → both history entries → explain the Wild Tides difference
- [x] T057 `docs/architecture.md`: an architecture map and a process map (one run from click to answer) in Mermaid, for the demo and the interview. (Done 2026-12-20 as `docs/architecture.html` instead, at the user's request for a full interactive map: a clickable system diagram with a 13-step run walkthrough, a simulation of the model-call limit, and sections on states, retries, restarts, read-only access, the rule check, clarification, follow-ups, data, code, failures, tests and limits. Every file, test and number in it was checked against the repo.)
- [ ] T058 [P] Optional: make the model client provider-neutral for OpenAI-compatible APIs (base URL, chat path and auth header from settings), and document how to add an adapter for non-compatible APIs (e.g. a different message format). See decision-log note on model swapping. (Not done: left out at close-out, 2026-12-21.)
- [ ] T055 [P] Optional: `evals/` with about 20 real-model questions, automatic checks and a dated report (Not done: left out at close-out, 2026-12-21.)
- [ ] T056 Export and clean the agent transcripts into `docs/sessions/` (credentials and unrelated personal info removed)

## Dependencies and order
- Phase 1 → Phase 2 → **US3 (Phase 3)** → **US1 (Phase 4, MVP)** → US2 → US4 → US6 → US5 → Polish.
- Within each story, the tests come first and must fail before the implementation.
- [P] tasks touch different files and can be done side by side.
