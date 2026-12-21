# Requirements traceability

This file connects each line of the take-home brief to:

- the requirement (FR) or success criterion (SC) that covers it in [`spec.md`](../specs/001-chat-over-datasets/spec.md)
- the design decision in [`research.md`](../specs/001-chat-over-datasets/research.md) (R1–R13), the [decision log](decision-log.md) (D1…) or a contract in [`contracts/`](../specs/001-chat-over-datasets/contracts/)
- the tasks in [`tasks.md`](../specs/001-chat-over-datasets/tasks.md) that build it
- the test or check that shows it works

**The brief's words are quoted exactly**, not paraphrased. A paraphrase can quietly narrow a requirement, and a check against the paraphrase can't notice (see the correction log at the end). Where one brief sentence holds several asks, it is split across rows, and each row quotes its part.

The **Status** column is updated as the build moves forward: *Planned*, *Built*, *Verified* (the test or check passed).

ID prefixes follow the brief's sections: **F** = the opening paragraphs, **B** = "What to build", **C** = the paragraph after it, **S** = "What to submit" and "Interview walkthrough".

## Opening paragraphs

| ID | The brief says | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| F1 | "Submit within 48 hours of your agreed start time." | — (process) | — | all | Commit timestamps | Set aside: the **user** said on 2026-12-20 to disregard the submission deadline |
| F2 | "Design and build a chat app from scratch that people can connect to different datasets." | FR-003, FR-005, FR-009 | R1 (hand-written loop), R8 (discovery), D17 (attach any dump) | T030–T032, T042, T047, T059–T062 | `test_loop.py`, `test_own_dataset.py`, `test_conversations.py`, `test_follow_ups.py` | Verified: questions over the bundled dataset and an attached one (Pagila, real run 04c68b44), with schema discovery through MCP (D60, D61), and follow-up questions in a chat thread (D62, T059–T062): a real 5-turn chat on the page understood "the last 7 days", "those artists" and "those songs" from earlier turns, and carried on after a restart (conversation 83d49c03) |
| F3 | "Users can ask a question, save it, and run it again as the data changes." | FR-019, FR-020, FR-023, FR-028 | data-model (`saved_questions`, `runs`) | T036–T040 | `test_questions.py`, `test_cli.py`, demo | Verified with real runs: saved question 2 run from the page, batch applied, re-run from the CLI (D53) |
| F4 | "Choose a user and a dataset for your demo." | Assumptions (persona `asha_commutes`, music dataset) | R11 | T002 | `datasets/music/DATASET.md` | Verified: user Asha (`asha_commutes`) on the bundled listening history; every real playlist run uses them |
| F5 | "We'll provide Sarvam model credits." | FR-009, FR-034 | R2, R13 | T016, T017 | Tests run with no key (SC-003) | Verified: one command, `docker compose run --rm backend pytest`, runs every test with no key and no credits (343 backend tests, one of which runs the 31 page tests with the Node in the image, D51); MCP has its own 45. Real-model runs are listed in docs/research/deepseek-on-sarvam.md |
| F6 | "Choose a question that fits your dataset and involves a rule you can verify." | FR-015, SC-001 | R3 (`submit_answer`), contracts/answer-schema | T026, T029 | `test_rule.py`, `test_verify.py` | Verified: the rule check is tested, and every completed real playlist run passed it (all five: e63f3978, 4b98305e, 30da85d9, 6c1455d6, b370b235) |
| F7 | "After a week of new listening history, you want a fresh playlist and you still want to see last week's." | FR-022, FR-024, FR-028 | D14 (runs keep a snapshot) | T039, T044 | Demo: both history entries | Verified: History list and stored traces (T039, D53); traces kept across restarts (D58, D59) |

## What to build

| ID | The brief says | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| B1 | "Support one SQL or NoSQL database technology of your choice." | FR-001 | plan: Postgres 16 | T006–T008 | `docker-compose.yml` | Verified: PostgreSQL 16 only (one `db` container); every test and real run uses it |
| B2 | "Bundle a shareable dataset of at least 1,000 records and load it on first startup." | FR-002 | R11; init scripts run only on an empty volume (D7) | T002, T008 | 7,810 rows; restart does not reload | Verified (step 2a) |
| B3 | "Provide a command or UI flow to attach a second dataset in the same technology." | FR-003 (corrected: any PostgreSQL dump, Pagila bundled) | R11, D17, contracts/cli `attach-dataset` | T003, T047 | `attach-dataset.sh pagila` and `attach-dataset.sh <name> <file>`; `test_own_dataset.py` | Verified (D60): `attach-dataset.sh`, tested by `test-attach-dataset.sh` (breaks caught 7 of 7); Pagila attached and answered by the real model (run 04c68b44) |
| B4 | "Discover its tables or collections, fields, and available type information automatically." | FR-004 | R8, contracts/mcp-tools (`list_tables`, `describe_table`) | T010, T042 | `try_tools.py`; `test_own_dataset.py` | Verified (D61): Pagila's 22 tables and views discovered with no code; real run 04c68b44 answered from them |
| B5 | "A reviewer should be able to use different field names without editing code or writing a schema." | FR-005 | R8; the rule check uses the model's `field_mapping` | T029, T048 | `test_own_dataset.py` | Verified (D60, D61): `scripts/test-own-dataset.sh` passes the rule check on `song`/`dur`/`heard_on` from the model's mapping alone, and fails with the wrong unit |
| B6 | "Ask for clarification when a field's meaning is ambiguous." | FR-006 | R8 (ambiguity flags), contracts/answer-schema `ask_user_clarification` | T041–T043 | `test_clarification.py` | Verified (D54): flags in the prompt, the run pauses without a model slot, the answer is stored per dataset and resumes the same run; checked in a browser; verified with the real model: it asked about `tracks.length`, the page's answer resumed the run, rule check passed (D55) |
| B7 | "Build one web, mobile, or desktop frontend." | FR-007 | R12 (plain HTML/JS served by the backend) | T034, T039 | Quickstart step 2 | Verified: one web page, now a chat thread (D62): asks, follows up, saves, follows live and lists history (T034, T039, T061); checked in a browser at desktop and phone widths, and used for the real 5-turn chat (T062) |
| B8 | "Expose read-only dataset tools through a Model Context Protocol (MCP) server." | FR-008, FR-010 | R10, D4, D6, D8, D9, contracts/mcp-tools | T009–T011 | `test_sqlguard.py`, `test_readonly.py` | Verified (45 tests, step 2b) |
| B9 | "Use DeepSeek V4.1 Flash through Sarvam Token Factory to select tools and answer from their results." | FR-009 | R1, R2 (probe) | T016, T030–T032, T035 | Real-model smoke check | Verified: every real run (docs/research/deepseek-on-sarvam.md) chose tools through the loop and submitted its answer as a tool call |
| B10 | "Lead with the answer." | FR-012 | R3 (`headline` field first) | T031, T034 | UI renders the headline first | Verified (step 4i: the page shows the headline first; `view.test.mjs` checks the order) |
| B11 | "For a comparison, show labeled values and units in a table or chart." | FR-013 | contracts/answer-schema (column `label`, `unit`) | T031, T049 | Pagila comparison check | Verified: real run 04c68b44 on Pagila answered with a table labelled USD and count; the page draws it (`view.test.mjs`) |
| B12 | "For a recommendation, show what was selected and why." | FR-014 | contracts/answer-schema (`selections[].reason`) | T031 | `test_loop.py` | Verified: real playlist runs (b370b235) list each selection with its reason on the page (`view.test.mjs`) |
| B13 | "While a run is in progress, let the user inspect each tool call, its relevant inputs, status, and a short result or error." | FR-016, SC-008 | R7 (SSE + `Last-Event-ID`), data-model `run_events` | T023, T028, T033, T034 | `test_sse.py` | Verified (step 4h: live SSE stream, `test_sse.py`; step 4i: the page shows one row per tool call with its inputs, SQL, status and short result or error, updated live, `view.test.mjs`, checked in headless Chromium) |
| B14 | "Keep the trace accessible from run history for both frontend and CLI runs." | FR-017, SC-006 | Events stored in Postgres, not only streamed | T023, T039, T044 | `test_recovery.py`, `show-run` | Verified for the page and CLI (any run in History opens its stored trace; `show-run` prints it, T039); traces survive restarts (`test_recovery.py`) |
| B15 | "Show observable tool activity and redact credentials." | FR-016, FR-018, SC-007 | R10, `redact.py` applied before every write | T014, T023 | `test_redaction.py` (plants a fake secret) | Verified: `redact.py` verified (10 tests, step 2d); wired into trace writes by `append_event` (T023, step 3b; `test_events.py` reads back what was stored); the live stream sends only stored, already-redacted events, checked by `test_sse.py` with a planted fake key) |
| B16 | "Let users save and run questions from the chat frontend." | FR-019 | contracts/http-api `/api/questions` | T037, T039 | `test_questions.py`, page tests, browser check | Verified: question 2 run from the page by clicking Run, real model, 2026-12-19 |
| B17 | "Provide a CLI command such as run-question \<id\> that triggers the same backend to run a saved question…" | FR-020 | Principle III (one backend, thin clients), contracts/cli | T038 | `test_cli.py` | Verified: real `run-question 1` and `2`, exit 0; tests cover same key on resend, resume, exit codes (D53) |
| B18 | "…while the frontend is closed." | FR-020 | All processing in the backend container | T038 | Demo: CLI run with no browser open | Verified: real CLI runs with no page open, 2026-12-19 |
| B19 | "Show when each run happened, its status, and its answer or a useful failure message." | FR-022, SC-009 | R9 (failure catalogue) | T015, T039, T046 | `test_messages.py` | Verified: catalogue (14 types); History and `list-runs` show time, status and answer or failure; a failure leads with its message and keeps the detail in the trace (T046) |
| B20 | "Run against the current data…" | FR-023 | No answer cache | T024 | Demo: Wild Tides difference (139 → 140) | Verified: question 2 answered a tie at 3 before the batch and Wild Tides 15 after it, with real runs on 2026-12-19 (D53) |
| B21 | "…and preserve earlier results across restarts." | FR-024, FR-025 | R6, Docker volume | T044, T045 | `test_recovery.py` | Verified (D58, D59): `test_recovery.py`, `test_shutdown.py`, and real restarts during runs on 2026-12-20; no model call starts after the stop signal |
| B22 | "If a caller loses its connection, retrying the same request should recover the original run and its result." | FR-026 | R4 (client key, UNIQUE constraint) | T019, T022 | `test_idempotency.py` | Verified (step 3c: `test_idempotency.py`, retry after completion and after a restart) |
| B23 | "Two concurrent copies of that request should resolve to one run." | FR-026, SC-005 | R4 (`INSERT … ON CONFLICT DO NOTHING`) | T019, T022 | `test_idempotency.py` | Verified (step 3c: `test_idempotency.py`, 10 simultaneous copies → 1 run, 1 model call; `test_run_service.py` races 10 connections) |
| B24 | "Deliberately running the same saved question again should create a new history entry." | FR-028 | R4 (one key per click, not per question) | T019, T022 | `test_idempotency.py` | Verified (step 3c: `test_idempotency.py`, a new key for saved question 1 → a new run) |
| B25 | "For a single running service instance, allow at most two model calls in flight across the chat client and command combined." | FR-029, SC-004 | R5 (`ModelGate` around each model call) | T020, T021, T024 | `test_concurrency.py` | Verified (step 3c: `test_concurrency.py`, peak exactly 2 counted by the gate and by the fake model; fails if the gate is bypassed) |
| B26 | "Make the limit configurable." | FR-029 | `MAX_MODEL_CALLS` env var | T001, T012 | `test_concurrency.py` | Verified (step 3c: `test_concurrency.py` with `MAX_MODEL_CALLS=3` → peak 3) |
| B27 | "When five distinct requests arrive together, accept all five, keep their status available, and finish them as capacity becomes available." | FR-030, SC-004 | R5 (queue, never reject; `waiting_for_model` status) | T020, T024 | `test_concurrency.py` | Verified (step 3c: `test_concurrency.py`, 5 accepted at once, all visible, a waiting run starts within 1 s of a release, all 5 succeed) |

## After "What to build"

| ID | The brief says | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| C1 | "You choose where the processing lives and what the two entry points share." | FR-020, Principle III | plan: the backend owns everything; UI and CLI are both HTTP clients | T025, T038 | Design-decisions doc, question 1 | Verified: all processing is in the backend; the page and the CLI are HTTP clients of it (T038). CLI runs appear in the page's History, and the page's in `list-runs` |
| C2 | "Use Docker Compose for the backend." | FR-032 | plan structure, D1 | T006 | `docker-compose.yml` | Verified: all three services start with one command (Phase 2 checkpoint) |
| C3 | "Once the documented prerequisites and SARVAM_API_KEY are in place, one command from a fresh clone should start the backend and make the client ready to open." | FR-032, SC-002 | quickstart, D1 | T050, T051 | Fresh-clone check | Verified (T051): with a fake key on 2026-12-20, a fresh clone started with one command and every README command worked; with the real key on 2026-12-21, the **user** cloned into a new folder, set only `.env`, started with `docker compose up -d --build` on APP_PORT=8090, ran `run-question 2` (it asked about the time column, answered on the page through the CLI's link), ran it again, added the batch and saw Wild Tides lead; then removed the copy |

## What to submit, and the interview

| ID | The brief says | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| S1 | "Share a repository we can clone and the commands to start the app, run a saved question, and run the tests." | FR-032, FR-034 | quickstart | T050 | README | Met: public repo github.com/ahen-can/boom-chat-app; the README gives the start, run-question and test commands, checked from a fresh clone with a fake key and with the real key (T051) |
| S1a | "Include credit-free tests for your dataset rule, duplicate requests, and the concurrency limit." | FR-034, SC-003 | R13 (FakeModel) | T017, T019, T020, T026 | `pytest` with no key | Verified (duplicate requests and the limit in step 3c; the rule in step 4b: `test_rule.py`, `test_verify.py`, no key needed) |
| S1b | "For the limit test, submit five distinct requests and use a fake model to hold two calls open. Check that all five runs are visible, that another call can start when one finishes, and that all five complete without ever exceeding two simultaneous calls." | SC-004 (corrected: now names all four checks), User Story 3 | R5, R13 | T020 | Four separate assertions in `test_concurrency.py` | Verified (step 3c: `test_limit_of_two_with_five_runs` checks all four, 25 rounds plus 10 under CPU load; fails if the gate is bypassed) |
| S2 | "Save and run a question in the client. Add a small, reproducible batch of records, then run the same question from the command line. Show both history entries and use the changed records to explain one difference you expected to see." | FR-033 | R11 (`add_batch.sql`: Wild Tides) | T040, T054 | `test-add-batch.sh`, recording | Rehearsed with real runs (D53): tie at 3 before, Wild Tides 15 after; recording in T054 |
| S3 | "Explain what the client and command share, where the concurrency limit is enforced, and how you recognize a retried request. If the service restarts during a model call, what will the user see, and could a second paid call occur? Describe one trade-off and one thing you deliberately left out." (one page maximum) | — | design bank → `docs/design-decisions.md`, decision log | T052 | The doc | Written: `docs/design-decisions.md` (680 words), answering each question; checked against the code (the restart message is quoted word for word from `messages.py`) |
| S4 | "Share readable links or transcript exports for the sessions you used on this assignment. Remove credentials and unrelated personal information before sharing." | — | — | T056 | `docs/sessions/` | Left to the user: export the sessions, convert them with `scripts/export-transcript.py` (removes the email and unrelated personal content, masks credentials, refuses to write if a check fails), and search them for the key before pushing to `docs/sessions/` |
| S5 | "In the next interview, we'll walk through your submission together. Please have your repository ready." | — (process) | `docs/architecture.html` (T057), this file, the decision log | T057 | — | Ready: `docs/architecture.html` (T057), `docs/design-decisions.md`, this file and the decision log |

## Reverse check: spec items that go beyond the brief

These requirements are our own additions. Each one supports a brief line but isn't asked for word for word:

| Spec | Why we added it | Supports |
|---|---|---|
| FR-011 (cap on model steps per run) | Stops a looping model from spending credits without end | F5, B25 |
| FR-021 (`list-runs`, `show-run`) | Lets a reviewer see CLI history without opening the UI | B14, B19 |
| FR-027 (same key with a different body → 422) | Without it, a reused key would quietly return the wrong run | B22 |
| FR-031 (backoff with jitter on 429/503; no retry once a request may have been billed, D64) | Sarvam returns `model_overloaded`. Without retries, the queued runs from B27 would fail; retrying a timeout could be a second paid call | B27 |
| SC-001 (9 of 10 runs pass the rule check) | Makes "a rule you can verify" measurable | F6 |

## Correction log

Changes made after a requirement was found to be narrower than the brief.

| Date | Item | What was wrong | Fix | Found by |
|---|---|---|---|---|
| 2026-12-18 | B3, F2, B5 | The spec turned "attach a second dataset" into a Pagila-only command. Read together, "people can connect to different datasets" (F2) and "a reviewer should be able to use different field names" (B5) mean a reviewer must be able to attach *their own* data. This file didn't catch it: its "brief asks" column was a paraphrase, and its proof column already named Pagila, so it recorded the narrowing instead of testing it. | FR-003, User Story 5, the CLI contract, the quickstart, plan, T047 and T048 now cover any PostgreSQL dump (name + file), with Pagila as the bundled example. The test uses a dump with unfamiliar names. This file now quotes the brief exactly. | The engineer, by asking whether a reviewer's own dataset was planned |
| 2026-12-18 | S1b | SC-004 named three of the brief's four limit-test checks; "another call can start when one finishes" was only in User Story 3 and the tasks. | SC-004 now names all four. | Full wording check prompted by the B3 finding |
| 2026-12-18 | C2 | FR-032 didn't say "Docker Compose"; that was only in the assumptions. | FR-032 now says it. | Same check |
| 2026-12-18 | F7, S5 | Two brief sentences had no row of their own: "you still want to see last week's" and "have your repository ready". Both were covered implicitly. | Rows F7 and S5 added. | Same check |


## Success criteria: where each stands (audit, 2026-12-20)

| Criterion | Status |
|---|---|
| SC-001 (9 of 10 playlist runs pass the rule check) | Partly measured: every real playlist run so far passed (5 of 5: e63f3978, 4b98305e, 30da85d9, 6c1455d6, b370b235); 10 runs were never made in a row |
| SC-002 (fresh clone to first question in 10 minutes, README only) | Met, and repeated by the user with the real key (2026-12-21): a no-cache build in 68 s and a first start in 17 s, plus downloading the base images (T051) |
| SC-003 (suite passes with no key, under 2 minutes) | Met, narrowly: 392 backend tests in 100 s on this laptop (2026-12-21) |
| SC-004 (concurrency test) | Met: `test_concurrency.py`, 35 rounds (D35) |
| SC-005 (duplicates and a retry make 1 run) | Met: `test_idempotency.py` |
| SC-006 (every run has a trace after a restart) | Met: `test_recovery.py`, real restarts (D58, D59) |
| SC-007 (no credential stored) | Met: planted-key tests in `test_redaction.py`, `test_events.py`, `test_sse.py` |
| SC-008 (first trace step within 2 s) | Met for the run starting: the "running" event arrived 0.01 to 0.08 s after submitting in the last 12 real runs. The first tool call took 1.4 to 3 s, since it waits for the model's first reply |
| SC-009 (every failure message says what happened, whether there's an answer, and what next) | Met: `test_messages.py` checks each failure type |
