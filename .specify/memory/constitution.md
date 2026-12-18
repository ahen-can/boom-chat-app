# boom-chat-app Constitution

## Core Principles

### I. Grounded and Verifiable Answers
- Every value in an answer MUST come from a tool result returned during the same run. The model
  MUST NOT invent rows, names or numbers.
- Where a question carries a rule (limits, uniqueness, time windows), plain code MUST check the
  answer against the database after the model finishes. The result of that check is shown to the
  user. The model never grades itself.
- When a field's meaning is ambiguous, the system MUST ask the user rather than guess, and the
  question MUST name the field.

Rationale: models report confidence they have not earned. Correctness has to be checked outside
the model.

### II. Read-Only by Construction
- Dataset access MUST go through MCP tools that connect as a database role holding only read
  permissions.
- Every query MUST run in a read-only transaction with a statement timeout and a row cap.
- Statements other than a single SELECT MUST be rejected before execution.
- Safety MUST NOT depend on prompt wording or tool annotations. No tool may send data outside the
  system.

Rationale: annotations are hints. Prompt injection in data is possible. Removing the write and
exfiltration paths removes the damage.

### III. One Backend, Thin Clients
- All processing (model loop, tools, limits, idempotency, history) MUST live in the backend
  service.
- The web client and the CLI MUST be thin clients of the same HTTP API. Neither holds the API key
  or business logic.
- A run MUST complete with every client closed.

### IV. Correct Under Retries, Restarts and Load
- Creating a run MUST be idempotent per client-supplied key. Duplicates, including concurrent
  ones, MUST resolve to one run. The database enforces this, not application checks.
- Model calls MUST pass through one configurable limiter. Requests over the limit MUST be
  accepted and queued visibly, never rejected.
- Run state and trace events MUST be persisted before they are reported.
- After a restart, interrupted runs MUST end in a clear, honest state. They MUST NOT be silently
  re-billed.

### V. Credit-Free Tests First (NON-NEGOTIABLE)
- The behaviours the brief grades (the dataset rule, duplicate requests, the concurrency limit)
  MUST have automated tests that use a fake model, need no API key, and are written before the
  code they test.
- The full test suite MUST run with one documented command.
- Tests against the real model (evals) are optional extras and MUST NOT be required for the
  suite to pass.

### VI. Observable and Honest
- Users MUST be able to see each tool call's inputs, status and short result or error, live and
  later from history.
- Credentials MUST be redacted from everything shown or stored.
- Failure messages MUST say what happened, what it means (answer produced? cost incurred?) and
  what to do next.
- Answers lead with the result.

### VII. Simplicity
- Prefer the fewest moving parts that meet the brief: one database technology, one frontend, no
  build step for the client, a hand-written agent loop, and no services beyond what the brief
  needs.
- Every added dependency or component MUST be justified in the plan's Complexity Tracking table.

## Technical Constraints
- **Database:** PostgreSQL 16, one server. Datasets and application state are kept in separate
  databases.
- **Model:** DeepSeek V4.1 Flash through Sarvam Token Factory. The model ID and the limit are
  configuration, not code.
- **Runtime:** Docker Compose. With prerequisites and `SARVAM_API_KEY` in place, one command from
  a fresh clone starts everything and serves the client.
- **Data:** the bundled dataset is synthetic and redistributable. The second dataset is Pagila
  v3.1.0 (PostgreSQL License).
- **Personal data:** none. Secrets live only in `.env`, which is never committed.

## Development Workflow
- Spec Kit flow: constitution → specify → clarify (if needed) → plan → tasks → analyze →
  implement.
- Each user story is delivered as an independently testable slice. Graded behaviours come first.
- A task is done when its tests pass in the Compose environment and the README still works from a
  fresh clone.
- Commits are small and descriptive. Generated artefacts (specs, plans, tasks) are committed with
  the code they govern.

## Governance
- This constitution overrides conflicting preferences in other documents.
- Amendments are made by editing this file with a version bump (MAJOR for removed or redefined
  principles, MINOR for added ones, PATCH for wording) and a note in the Sync Impact Report.
- Every plan MUST include a Constitution Check. Every deviation MUST be recorded with its
  justification.

**Version**: 1.0.0 | **Ratified**: 2026-12-18 | **Last Amended**: 2026-12-18
