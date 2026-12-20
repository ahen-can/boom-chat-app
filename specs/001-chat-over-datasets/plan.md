# Implementation Plan: Chat over datasets with saved, re-runnable questions

**Branch**: `claude/eager-heisenberg-rju4gx` (spec dir `001-chat-over-datasets`) | **Date**: 2026-12-18 | **Spec**: [spec.md](./spec.md)

## Summary

A chat app where users ask questions about a Postgres dataset; DeepSeek V4.1 Flash (via Sarvam) answers by calling read-only tools on an MCP server.

**How it works:**
- One FastAPI backend owns everything: the hand-written agent loop, a semaphore around each model call, idempotent run creation backed by a Postgres UNIQUE constraint, durable runs and trace events, the SSE live trace, saved questions, clarifications and a code-level rule check.
- The web client (static HTML/JS served by the backend) and the CLI (`run-question` etc.) are thin clients of the same HTTP API.
- Docker Compose starts `db`, `mcp` and `backend` with one command.
- The bundled dataset is the synthetic listening history; Pagila v3.1.0 is the bundled example of an attachable dataset; reviewers can attach their own PostgreSQL dumps with the same command.

## Technical Context

**Language/Version**: Python 3.13 (backend, MCP server, CLI); HTML/CSS/JS ES modules (client, no build step)

**Primary Dependencies**:
- FastAPI and uvicorn (API, SSE)
- httpx (Sarvam client, CLI)
- psycopg 3 with pool (Postgres)
- `mcp` official Python SDK (server and client, streamable HTTP)
- sqlglot (SQL statement validation)
- pytest and pytest-asyncio (tests)

**Storage**: PostgreSQL 16 in one container:
- `app` database: runs, events, questions, datasets, clarifications
- one database per dataset: `ds_music`, `ds_pagila`

A named Docker volume keeps it across restarts.

**Testing**: pytest inside Compose (`docker compose run --rm backend pytest`). It also runs the web page's logic tests (Node's built-in runner, Node installed in the image; D51). The graded tests use `FakeModel` and a fake tool client. Integration tests use the real Postgres; there are no network calls to Sarvam.

**Target Platform**: Linux containers via Docker Compose; any host with Docker (Linux, macOS, Windows).

**Project Type**: Web service with a static web client and a CLI.

**Performance Goals**:
- First trace event within 2 s of submit when capacity is free
- Tool queries capped at 5 s
- A typical run takes 3–8 model calls

**Constraints**:
- ≤ `MAX_MODEL_CALLS` (default 2) concurrent model calls per instance
- Read-only dataset access
- No secrets outside `.env`
- One-command start

**Scale/Scope**: Single user, local. Two datasets (about 8k and 50k rows). One service instance.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | How the design satisfies it | Status |
|---|---|---|
| I Grounded and verifiable | The final answer is a `submit_answer` tool call carrying the IDs it used. The rule check re-queries the database through the read-only path, using the answer's field mapping. Ambiguous fields are flagged by discovery; the model must call `ask_user_clarification`, which names the field | Pass |
| II Read-only by construction | The MCP server connects as role `reader` (CONNECT plus SELECT only). Each query runs in `BEGIN READ ONLY`, `SET LOCAL statement_timeout`, with a row cap of 200. sqlglot allows exactly one SELECT/WITH statement. There are no outbound tools | Pass |
| III One backend, thin clients | The client and CLI only call `/api/*`. The key exists only in the backend's environment. Runs are asyncio tasks in the backend and need no client | Pass |
| IV Correct under retries, restarts, load | `runs.idempotency_key UNIQUE` with `ON CONFLICT DO NOTHING`. `ModelGate` semaphore around every model call. Events are written before publishing. Startup recovery fails runs that are mid-call, re-queues runs that never reached the model, and never re-bills silently | Pass |
| V Credit-free tests first | The rule, duplicate and limit tests are tasks that come before the run engine. FakeModel; one command | Pass |
| VI Observable and honest | `run_events` trace with inputs, status and a short result. Redaction filter on every stored or emitted string. Failure-message catalogue (research R9) | Pass |
| VII Simplicity | No client build. Hand-written loop. One DB server. The only extra service is the MCP server, which the brief requires (see Complexity Tracking) | Pass with one justified item |

**Post-design re-check**: Pass. No new violations after data model and contracts.

## Brief → spec → design traceability

| Brief item | Spec | Where it lives |
|---|---|---|
| One DB tech; ≥1,000 records loaded on first startup | FR-001, FR-002 | `db/init` scripts → `ds_music` (7,810 rows), loaded once by the Postgres entrypoint |
| Attach another dataset (any PostgreSQL dump; Pagila bundled) | FR-003 | Admin script `db/admin/attach-dataset.sh <name> <file.sql>` or `… pagila` (in the `db` container) → loads it into `ds_<name>`, grants `reader` SELECT only; the backend lists it on its next dataset listing and profiles it on its first run (D60) |
| Discover tables, fields, types; different names work | FR-004, FR-005 | `mcp` `list_tables` / `describe_table`; backend profile cache; rule check takes the answer's field mapping |
| Clarify ambiguous fields | FR-006 | Discovery flags; `ask_user_clarification` tool; `clarifications` table injected into the prompt |
| Step cap per run; independent rule check | FR-011, FR-015 | `agent/loop.py` (≤16 steps, D57); `rules/verify.py` re-queries via the read-only path |
| One frontend | FR-007 | `backend/app/static/` |
| Read-only MCP tools | FR-008, FR-010 | `mcp/server.py` |
| DeepSeek V4.1 Flash via Sarvam | FR-009 | `backend/app/agent/model.py` (`SarvamModel`) |
| Answer first; units; selections with reasons | FR-012–FR-014 | `submit_answer` schema ([contracts/answer-schema.md](./contracts/answer-schema.md)); client renderer |
| Live trace; kept in history; redacted | FR-016–FR-018 | `run_events`, SSE `/api/runs/{id}/events`, `redact()` |
| Save and run from the client; CLI with the frontend closed | FR-019–FR-021 | `/api/questions`, `/api/questions/{id}/runs`; `cli.py` |
| History; current data; restarts | FR-022–FR-025 | `runs` table; no answer cache; startup recovery |
| Retries; duplicates; deliberate re-run | FR-026–FR-028 | `Idempotency-Key`, UNIQUE constraint, request hash |
| ≤2 model calls; configurable; accept all 5 | FR-029–FR-031 | `ModelGate`; `MAX_MODEL_CALLS`; 202 + queued status; backoff |
| Docker Compose; one command | FR-032 | `docker-compose.yml` |
| README; credit-free tests | FR-034, SC-003–SC-005 | `README.md`; `backend/tests/` |
| Demo batch | FR-033 | Admin script `db/admin/add-batch.sh` (in the `db` container) |
| Design doc; transcripts | (submission) | `docs/design-decisions.md`; `docs/sessions/` |

## Project Structure

### Documentation (this feature)

```text
specs/001-chat-over-datasets/
├── spec.md
├── plan.md              # this file
├── research.md          # Phase 0 decisions
├── data-model.md        # Phase 1 entities and states
├── quickstart.md        # Phase 1 validation guide
├── contracts/
│   ├── http-api.md      # backend HTTP API + SSE
│   ├── cli.md           # CLI commands
│   ├── mcp-tools.md     # MCP tool contracts
│   └── answer-schema.md # submit_answer and ask_user_clarification schemas
├── checklists/requirements.md
└── tasks.md             # Phase 2 (/speckit-tasks)
```

### Source Code (repository root)

```text
docker-compose.yml
.env.example
README.md
db/
├── init/                    # run once by the postgres image on an empty volume
│   ├── 00-roles-and-dbs.sh  # app + ds_music databases, reader/app roles
│   └── 10-music.sh          # loads datasets/music/music.sql into ds_music, grants reader
└── admin/                   # run in the db container: add-batch.sh, attach-dataset.sh and their tests
datasets/
├── music/                   # synthetic dataset (built in the research phase): generate.py, music.sql, add_batch.sql, DATASET.md
├── pagila/                  # vendored v3.1.0 schema + data + LICENSE.txt
└── fixtures/own-sample.sql  # unfamiliar names, for the own-dataset test
scripts/test-own-dataset.sh  # attach the fixture, run test_own_dataset.py, drop it
mcp/
├── Dockerfile
├── server.py                # list_datasets, list_tables, describe_table, run_query
├── sqlguard.py              # single-SELECT validation
└── tests/
backend/
├── Dockerfile
├── pyproject.toml
├── app/
│   ├── serve.py             # entry point: uvicorn Server that stops runs when a stop begins (D59)
│   ├── main.py              # FastAPI app, startup (schema, recovery), static files
│   ├── config.py
│   ├── db.py                # pool + schema.sql
│   ├── schema.sql
│   ├── api/                 # runs, conversations (D62), questions, datasets, status routes; SSE
│   ├── runs/                # service (idempotent create), executor, recovery, events
│   ├── agent/               # loop.py, model.py (SarvamModel), gate.py (ModelGate), prompts.py, tools.py (MCP client)
│   ├── rules/               # playlist.py (check_playlist), verify.py (re-query via read-only path)
│   ├── datasets/            # profile.py (ambiguity flags), registry.py (dataset list from MCP)
│   ├── redact.py
│   ├── messages.py          # failure-message catalogue
│   ├── cli.py               # run-question, list-runs, show-run, list-questions
│   └── static/              # index.html, app.js, view.js (tested logic), styles.css, fonts/
└── tests/
    ├── fakes.py             # FakeModel, FakeTools
    ├── test_rule.py         # graded: dataset rule
    ├── test_idempotency.py  # graded: duplicate requests
    ├── test_concurrency.py  # graded: limit (5 runs, 2 held open)
    ├── test_recovery.py, test_shutdown.py, test_redaction.py, test_messages.py, ...
    └── js/view.test.mjs     # page logic, run by test_page_logic.py
evals/                       # optional: real-model question set + report
docs/
├── design-decisions.md      # one page, for submission
├── research/deepseek-on-sarvam.md
└── sessions/                # cleaned agent transcripts
```

**Structure Decision**: Three deployable units (`db`, `mcp`, `backend`), each a top-level folder with its own Dockerfile where needed. The CLI ships inside the backend image as console scripts, so `docker compose exec backend run-question 1` works and shares the backend's code without duplicating logic. It's still only an HTTP client of the API.

## Complexity Tracking

| Addition | Why needed | Simpler alternative rejected because |
|---|---|---|
| Separate `mcp` container | The brief requires dataset tools exposed through an MCP server. A real server, separately reachable, can be reused by any MCP client | Running the tools in-process as plain functions would not be "through an MCP server" |
| sqlglot dependency | A reliable single-statement, SELECT-only check before execution | Regex checks are bypassable (comments, CTEs, semicolons in strings). The read-only role and transaction remain the real guard; this is defence in depth with clearer errors |
| Database per dataset | Pagila hard-codes the `public` schema and its own types; isolating it avoids rewriting vendor SQL | A schema per dataset would require editing Pagila's SQL |
