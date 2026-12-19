# Phase 0 Research: decisions

Each entry gives the decision, why, and the alternatives considered. Provider facts come from a live probe on 2026-12-18 (13 calls, ≈₹0.15). It's summarised in `docs/research/deepseek-on-sarvam.md`.

## R1. Agent loop: hand-written vs framework
- **Decision:** a hand-written loop of about 100 lines over Sarvam's OpenAI-compatible Chat Completions (`POST https://api.sarvam.ai/v2/chat/completions`, header `api-subscription-key`).
- **Rationale:** we need a hook at every step: the gate around each model call, persisted trace events, pausing for clarification, `reasoning_content` handling, a step cap.
  - Anthropic's "Building effective agents" recommends starting from the raw API.
  - 12-Factor Agents (HumanLayer) says "own your control flow".
  - Sarvam's agent guide asks for a max loop count and limits enforced in code.
- **Alternatives:** LangChain/LangGraph (Sarvam ships an integration), OpenAI Agents SDK, Pydantic AI. They're faster to start with, but hide prompts and make per-call gating and pause/resume harder.

## R2. Model behaviour on Sarvam (probe results)
- Model `deepseekv4.1-flash-1017`, set by the env var `MODEL_ID`.
- **`reasoning_content`:** DeepSeek's docs say it must be returned, but Sarvam does **not** enforce this (200 with or without). **Decision:** keep it in the message history within a run, because it's cheap and mostly cached. Drop it across runs. Never display it. Implemented as the setting `RESEND_REASONING`, on by default (D40, which supersedes D24's reversal of this point).
- **Several tool calls per reply are common.** Decision: run them one after another and append one `tool` message per `tool_call_id` before the next model call.
- **The model writes narration in `content` alongside tool calls.** Decision: record it as a `model_note` trace event.
- **Told only table names, the model wrote SQLite SQL.** Decision: the system prompt and the `run_query` description state **PostgreSQL 16**. SQL errors are returned verbatim, credentials redacted, as tool results so the model can correct itself.
- **Caching:** `usage.prompt_tokens_details.cached_tokens` is best-effort. Decision: the system prompt + tool list + schema summary come first and stay byte-stable per dataset.
- **Raw tool-call text:** Sarvam reports raw tool-call text leaking 0.08% of the time. Decision: if `content` contains tool-call markup and `tool_calls` is empty, record a failed step and re-prompt once.

## R3. Answer structure: `submit_answer` tool vs JSON mode
- **Decision:** the model must end by calling `submit_answer` (schema in contracts/answer-schema.md).
- **Rationale:** it enforces answer-first structure, units and reasons in code. It carries the field mapping and selected IDs that the rule check needs. It also avoids DeepSeek's JSON-mode quirk, where invalid JSON comes back as blank content.
- **Alternatives:** `response_format: json_schema` (fine, but a second mechanism alongside tools); free text (can't be checked).

## R4. Idempotency
- **Decision:** the client sends an `Idempotency-Key` (UUID) per user action, which is required on run-creation endpoints. `runs.idempotency_key` is UNIQUE.
  - `INSERT ... ON CONFLICT (idempotency_key) DO NOTHING RETURNING *`. If nothing comes back, select the existing row.
  - If its `request_hash` differs → **422**. Otherwise → **200** with the existing run (the first creation returns **202**).
  - The CLI generates one key per invocation and retries with the same key on connection errors.
  - The web client disables the Run button while a request is pending and retries with the same key on network failure.
- **Rationale:** the database guarantees one winner under concurrency, which a check-then-insert can't (race condition). Follows Brandur Leach's Postgres design, the IETF `Idempotency-Key` draft (422 for key reuse with a different payload), and Arpit Bhayani's 2026 note on idempotency for AI agents.
- **Alternatives:** dedupe by question text plus a time window. Rejected: it would block the deliberate re-runs the brief requires (B24).

## R5. Concurrency limit
- **Decision:** `ModelGate` is an `asyncio.Semaphore(MAX_MODEL_CALLS)` acquired around **each** model HTTP request, not around a whole run. It tracks `in_flight`, `waiting` and `peak` for `/api/status` and the tests. Runs are asyncio tasks created on acceptance. A run that has to wait records a `waiting_for_model` event.
- **Rationale:**
  - The brief limits model calls in flight, not runs.
  - A run holds no slot while tools or the database work, or while it waits for a clarification.
  - One backend process means one semaphore shared by client and CLI requests.
- **Provider rate limits** are separate: retry 429/502/503/504 and timeouts with capped, full-jitter exponential backoff (base 1 s, cap 20 s, 4 tries), released from the gate while sleeping. 400/401/402/403/404 are not retried. Refs: OpenAI cookbook on rate limits and its parallel request processor; Marc Brooker, AWS Builders' Library.
- **Alternatives:**
  - A gate per run (wastes capacity).
  - A Postgres advisory lock or Redis counter, needed only with several instances. Deliberately left out: the brief says single instance.

## R6. Durability and restart behaviour
- **Decision:** every state change and trace event is written to `app` before it is published.
- **On startup:**
  - runs in `running` or `waiting_for_model` are marked `failed` with the "interrupted" message
  - runs in `queued` that never made a model call are re-queued, which is safe because nothing has been billed
  - `needs_clarification` runs are left as they are
- **Rationale:** the brief's design question asks about restarts. Sarvam offers no request idempotency, so resuming a mid-call run would pay a second time. We choose an honest failure plus a one-click re-run.
- **Alternatives:** auto-resume from the last checkpoint (durable-execution style: Temporal, Inngest). Rejected for now: one extra paid call, and more machinery.

## R7. Live trace transport
- **Decision:** SSE at `GET /api/runs/{id}/events`. Each event has a monotonic `id` (the `run_events.seq`). The server replays events after `Last-Event-ID` from the database, then polls the database every 250 ms until the run reaches a terminal state.
- **Rationale:** a reconnecting client recovers everything it missed (the resumable-stream pattern documented by the Vercel AI SDK and TanStack AI). Polling the database keeps a single source of truth.
- **Alternatives:** WebSockets (two-way traffic isn't needed); in-memory pub/sub (lost on restart, and the database poll is cheap at this scale).

## R8. Discovery and ambiguity
- **Decision:** the profile is built from `information_schema` and `pg_stats`-free sampling (`SELECT ... LIMIT 5` per column), cached in `app.dataset_profiles` with a fingerprint (hash of tables, columns and types). It is refreshed on attach, or when the fingerprint changes at run start.
- **Ambiguity flags:**
  - numeric columns whose names suggest a quantity with no unit (`length`, `duration`, `time`, `size`, `amount`, `price`, `weight`)
  - tables with two or more timestamp columns
  The flags are listed in the prompt as "possibly ambiguous: ask before relying on them".
- **Rationale:** the model only sees what tools return. The flags make clarification reliable instead of lucky. An Oracle 2026 study found models detect ambiguity but often can't say which column causes it, so the flag and the question both name the column. FlexSQL (COLM 2026) supports exploring values as you go, so `describe_table` returns samples.
- **Alternatives:** no flags, relying on the model alone (less reliable); a user-written semantic layer (the brief forbids requiring a schema).

## R9. Failure messages
- **Decision:** a fixed catalogue keyed by failure type. Each message says what happened, whether an answer was produced, whether a model call may have been billed, and what to do next. The technical detail (status code, Sarvam `request_id`) goes into the trace only. Types:
  - `provider_timeout`
  - `provider_rate_limited` (after retries)
  - `out_of_credits` (402)
  - `auth_failed` (403)
  - `provider_unavailable`
  - `step_limit`
  - `tool_error_unrecovered`
  - `interrupted_by_restart`
  - `needs_clarification` (CLI)
  - `rule_failed` (answer shown with violations, status `succeeded_rule_failed`)
  - `no_valid_answer`

## R10. Security
- **Decision:** layered.
  1. The `reader` role has CONNECT on `ds_*` and SELECT on their tables, nothing else.
  2. `BEGIN READ ONLY` + `SET LOCAL statement_timeout = '5s'` + `fetchmany(200)`.
  3. sqlglot: exactly one statement, a `Select`/`Union`/`With` whose body is a select, rejected otherwise.
  4. No outbound tools.
  5. Tool output is fenced and labelled as data in the prompt.
  6. `redact()` masks DSNs, `password=`, `sk_...`-style keys and the value of `SARVAM_API_KEY` in every stored or emitted string.
  7. User input gets a 2,000-character limit and control characters are stripped.
- **Rationale:** Simon Willison's lethal trifecta (removing the exfiltration leg); the MCP blog (annotations are hints); Sarvam's guide (limits in tool code). Off-topic questions are declined by prompt and bounded by the step cap and `max_tokens`.
- **Left out:** user accounts, quotas, an off-topic classifier.

## R11. Datasets
- **`ds_music`:** The synthetic dataset built in the research phase, MIT, fixed seed. Timestamps relative to load time. `music.sql` is loaded by `db/init` only when the volume is empty (Postgres image semantics). Demo batch: `add_batch.sql`; expected difference: artist 251 "Wild Tides" becomes eligible.
- **`ds_pagila`:** Pagila v3.1.0 (commit fef9675). Vendored schema (52 KB) and data (3.0 MB) with its LICENSE. Loaded by `attach-dataset pagila` as the image superuser into its own database. `OWNER TO postgres` lines therefore work. `reader` gets SELECT afterwards.

## R12. Frontend
- **Decision:** one page, plain HTML/CSS/JS modules, served from the backend at `/`. Panels: chat and answer, live trace, saved questions, history. Comparisons render as tables; there's no chart library.
- **Rationale:** no build step in the one-command start (Principle VII), and the same approach as the author's other static app.
- **Alternatives:** React + Vite (adds a Node build stage).

## R13. Testing strategy
- **Graded, credit-free:**
  - `test_rule.py`: pure `check_playlist` cases, including renamed fields, ms vs s, window edges, inclusive bounds, duplicate artist, unknown track.
  - `test_idempotency.py`: two concurrent POSTs with the same key → one run; a retry after completion → same run and answer; a different body with the same key → 422; a deliberate re-run with a new key → new run.
  - `test_concurrency.py`: `MAX_MODEL_CALLS=2`, FakeModel gated by events. 5 distinct POSTs → all 5 listed with non-terminal status, `in_flight == 2` and `waiting == 3`, release one → a third call starts, release all → 5 succeeded and `peak == 2`.
- **Supporting:** recovery after a simulated restart, redaction with a planted secret, MCP read-only rejection (an INSERT, two statements, a timeout), failure-message coverage.
- **Optional evals:** about 20 questions with automatic checks (rule pass, execution-match vs a reference SQL, clarification triggered, no secrets) and a dated report. Backing: Hamel Husain, "Your AI Product Needs Evals".

## Sources checked during implementation

- **MCP Python SDK 2.x.** PyPI lists `mcp` 2.3.0 (https://pypi.org/project/mcp/). In 2.x, `FastMCP` is renamed `MCPServer` and transport settings moved to `run()` and the app methods: see the migration guide, https://py.sdk.modelcontextprotocol.io/v2/migration/. Source: https://github.com/modelcontextprotocol/python-sdk. We checked the installed package's signatures with `inspect` before writing the server.
- **Postgres first-start scripts.** The official image runs `/docker-entrypoint-initdb.d/*` only on an empty data directory (https://hub.docker.com/_/postgres, "Initialization scripts"). During that phase the server listens only on a local socket, so the health check uses `-h 127.0.0.1` and reports healthy only after the scripts finish.
- **Roles and privileges.** https://www.postgresql.org/docs/16/sql-grant.html and https://www.postgresql.org/docs/16/sql-createrole.html. `reader` has three independent layers: SELECT-only grants, `default_transaction_read_only = on` and `statement_timeout = 5s`. The MCP server adds a fourth (a READ ONLY transaction) and a fifth (the sqlglot single-SELECT check).
