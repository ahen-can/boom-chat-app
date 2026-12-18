# Requirements traceability

This file connects each line of the take-home brief to:

- the requirement (FR) or success criterion (SC) that covers it in [`spec.md`](../specs/001-chat-over-datasets/spec.md)
- the design decision in [`research.md`](../specs/001-chat-over-datasets/research.md) (R1–R13) or a contract in [`contracts/`](../specs/001-chat-over-datasets/contracts/)
- the tasks in [`tasks.md`](../specs/001-chat-over-datasets/tasks.md) that build it
- the test or check that shows it works

The **Status** column is updated as the build moves forward. The values are *Planned*, *Built* and *Verified*. *Verified* means the test or check passed.

ID prefixes come from the brief's sections: **F** = framing, **B** = build requirements, **C** = constraints, **S** = submission.

## Framing

| ID | The brief asks | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| F1 | Submit within 48 hours of the agreed start | — (process) | — | all | Commit timestamps | Planned |
| F2 | A chat app built from scratch that people can connect to different datasets | FR-003, FR-005, FR-009 | R1 (hand-written loop), R8 (discovery) | T030–T032, T042, T047 | `test_loop.py`, `test_renamed_fields.py` | Planned |
| F3 | Users ask a question, save it, and run it again as the data changes | FR-019, FR-020, FR-023, FR-028 | data-model (`saved_questions`, `runs`) | T036–T040 | `test_cli.py`, demo | Planned |
| F4 | Pick a user and a dataset for the demo | Assumptions (persona `asha_commutes`, music dataset) | R11 | T002 | `DATASET.md` | Planned |
| F5 | Sarvam credits are provided | FR-009, FR-034 | R2, R13 | T016, T017 | Tests run with no key (SC-003) | Planned |
| F6 | A question that fits the dataset and involves a rule you can check | FR-015, SC-001 | R3 (`submit_answer`), contracts/answer-schema | T026, T029 | `test_rule.py` | Planned |

## Build requirements

| ID | The brief asks | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| B1 | One SQL or NoSQL technology | FR-001 | plan: Postgres 16 | T006–T008 | `docker-compose.yml` | Built |
| B2 | A shareable dataset of at least 1,000 records, loaded on first startup | FR-002 | R11; init scripts run only on an empty volume | T002, T008 | 7,810 rows; restart does not reload | Verified (step 2a) |
| B3 | A command or UI flow to attach a second dataset | FR-003 | R11 (Pagila, one DB per dataset), contracts/cli `attach-dataset` | T003, T047 | Run `attach-dataset pagila`, then ask a question about it | Planned |
| B4 | Discover tables, fields and types automatically | FR-004 | R8, contracts/mcp-tools (`list_tables`, `describe_table`) | T010, T042 | `test_renamed_fields.py` | Built (MCP discovery tools; profile in T042) |
| B5 | Work with different field names without code edits or a schema | FR-005 | R8; rule check uses the model's `field_mapping` | T029, T048 | `test_renamed_fields.py` | Planned |
| B6 | Ask for clarification when a field is ambiguous | FR-006 | R8 (ambiguity flags), contracts/answer-schema `ask_user_clarification` | T041–T043 | `test_clarification.py` | Planned |
| B7 | One frontend | FR-007 | R12 (plain HTML/JS served by the backend) | T034, T039 | Quickstart step 2 | Planned |
| B8 | Read-only dataset tools through an MCP server | FR-008, FR-010 | R10, contracts/mcp-tools | T009–T011 | `test_sqlguard.py`, `test_readonly.py` | Verified (45 tests, step 2b) |
| B9 | DeepSeek V4.1 Flash via Sarvam picks tools and answers | FR-009 | R1, R2 (probe) | T016, T030–T032, T035 | Real-model smoke check | Planned |
| B10 | Lead with the answer | FR-012 | R3 (`headline` field first) | T031, T034 | UI renders the headline first | Planned |
| B11 | Comparisons: labeled values with units | FR-013 | contracts/answer-schema (column `label`, `unit`) | T031, T049 | Pagila comparison check | Planned |
| B12 | Recommendations: what was selected and why | FR-014 | contracts/answer-schema (`selections[].reason`) | T031 | `test_loop.py` | Planned |
| B13 | Inspect each tool call live (inputs, status, short result or error) | FR-016, SC-008 | R7 (SSE + `Last-Event-ID`), data-model `run_events` | T023, T028, T033, T034 | `test_sse.py` | Planned |
| B14 | The trace stays available in history for UI and CLI runs | FR-017, SC-006 | events stored in Postgres, not only streamed | T023, T039, T044 | `test_recovery.py`, `show-run` | Planned |
| B15 | Observable tool activity; credentials redacted | FR-018, SC-007 | R10, `redact.py` applied before every write | T014, T023 | `test_redaction.py` (plants a fake secret) | Planned |
| B16 | Save and run questions from the frontend | FR-019 | contracts/http-api `/api/questions` | T037, T039 | Quickstart step 3 | Planned |
| B17 | A CLI `run-question <id>` that uses the same backend | FR-020 | Principle III (one backend, thin clients), contracts/cli | T038 | `test_cli.py` | Planned |
| B18 | ...while the frontend is closed | FR-020 | All processing in the backend container | T038 | Demo: CLI run with no browser open | Planned |
| B19 | History shows the time, the status, and the answer or a useful failure message | FR-022, SC-009 | R9 (failure catalogue) | T015, T039, T046 | `test_messages.py` | Planned |
| B20 | Runs use the current data | FR-023 | No answer cache (R6 notes) | T024 | Demo: Wild Tides difference (139 → 140) | Planned |
| B21 | Earlier results survive restarts | FR-024, FR-025 | R6, Docker volume | T044, T045 | `test_recovery.py` | Planned |
| B22 | A retry after a dropped connection recovers the original run | FR-026 | R4 (client key, UNIQUE constraint) | T019, T022 | `test_idempotency.py` | Planned |
| B23 | Two concurrent copies give one run | FR-026, SC-005 | R4 (`INSERT … ON CONFLICT DO NOTHING`) | T019, T022 | `test_idempotency.py` | Planned |
| B24 | A deliberate re-run gives a new history entry | FR-028 | R4 (one key per click, not per question) | T019, T022 | `test_idempotency.py` | Planned |
| B25 | At most 2 model calls in flight across UI and CLI combined | FR-029, SC-004 | R5 (`ModelGate` around each model call) | T020, T021, T024 | `test_concurrency.py` | Planned |
| B26 | The limit is configurable | FR-029 | `MAX_MODEL_CALLS` env var | T001, T012 | `test_concurrency.py` | Planned |
| B27 | 5 requests arriving together: all accepted, visible, finished as capacity frees | FR-030, SC-004 | R5 (queue, never reject; `waiting_for_model` status) | T020, T024 | `test_concurrency.py` | Planned |

## Constraints

| ID | The brief asks | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| C1 | We choose where processing lives and what the two entry points share | FR-020, Principle III | plan: backend owns everything; UI and CLI are both HTTP clients | T025, T038 | Design-decisions doc, question 1 | Planned |
| C2 | Docker Compose for the backend | FR-032 | plan structure | T006 | `docker-compose.yml` | Built |
| C3 | One command from a fresh clone (with prerequisites and `SARVAM_API_KEY`) | FR-032, SC-002 | quickstart | T050, T051 | Fresh-clone check | Planned |

## Submission

| ID | The brief asks | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| S1 | Code + README (start, run a saved question, run the tests) | FR-032, FR-034 | quickstart | T050 | README | Planned |
| S1a | Credit-free tests: dataset rule, duplicate requests, concurrency limit | FR-034, SC-003 | R13 (FakeModel) | T017, T019, T020, T026 | `pytest` with no key | Planned |
| S1b | Limit test: 5 requests, fake model holds 2 open; all visible, a new call starts when one ends, all complete, never above 2 | SC-004 | R5, R13 | T020 | Four separate assertions in `test_concurrency.py` | Planned |
| S2 | 2–3 minute demo: save and run in client → add batch by script → same question from CLI → both history entries → explain one expected difference | FR-033 | R11 (`add_batch.sql`: Wild Tides) | T040, T054 | Recording | Planned |
| S3 | One-page design decisions (7 questions) | — | design bank → `docs/design-decisions.md` | T052 | The doc | Planned |
| S4 | Coding-agent sessions, cleaned | — | — | T056 | `docs/sessions/` | Planned |

## Reverse check: spec items that go beyond the brief

These requirements are our own additions. Each one supports a brief line but is not asked for word for word:

| Spec | Why we added it | Supports |
|---|---|---|
| FR-011 (cap on model steps per run) | Stops a looping model from spending credits without end | F5, B25 |
| FR-021 (`list-runs`, `show-run`) | Lets a reviewer see CLI history without opening the UI | B14, B19 |
| FR-027 (same key with a different body → 422) | Without it, a reused key would quietly return the wrong run | B22 |
| FR-031 (backoff with jitter on 429/503) | Sarvam returns `model_overloaded`. Without retries, the queued runs from B27 would fail | B27 |
| SC-001 (9 of 10 runs pass the rule check) | Makes "a rule you can check" measurable | F6 |
