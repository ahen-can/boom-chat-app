# Feature Specification: Chat over datasets with saved, re-runnable questions

**Feature Branch**: `claude/eager-heisenberg-rju4gx` (spec directory `001-chat-over-datasets`)

**Created**: 2026-12-18

**Status**: Draft

**Input**: Engineering take-home brief (summarised).
- Build, from scratch, a chat app that people connect to datasets. Users ask a question, save it, and run it again as the data changes.
- Example: "Make me a playlist for my 30-minute commute using songs I played in the last 30 days. Use each artist at most once." After a week of new listening, the user wants a fresh playlist and still wants to see last week's.
- Requirements:
  - one SQL/NoSQL technology with a bundled ≥1,000-record dataset loaded on first startup
  - a command to attach further datasets, including the reviewer's own; automatic schema discovery; clarification on ambiguous fields
  - one frontend; read-only dataset tools via MCP; DeepSeek V4.1 Flash via Sarvam Token Factory
  - answer-first results with labeled values and units; a live, inspectable, redacted trace kept in history
  - saved questions runnable from the UI and from a CLI command while the frontend is closed
  - trustworthy history across restarts; idempotent retries
  - at most two model calls in flight (configurable), with five simultaneous requests all accepted and visible
  - Docker Compose with a one-command start

**Demo persona**: Asha (`asha_commutes`), a commuter whose listening history is the bundled dataset.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Ask a question and get a grounded, rule-checked answer (Priority: P1)

Asha types "Make me a playlist for my 30-minute commute (28–30 minutes inclusive) using songs I played in the last 30 days, each artist at most once."
- While the run is in progress she watches each step: which tool was called, with what inputs, its status, and a short result.
- The answer appears first: a playlist with each track's artist and duration and a one-line reason per pick, then the total duration and a visible "rule check passed" mark.

**Why this priority**: This is the product. Every other story builds on a run producing a trustworthy answer.

**Independent Test**: With the bundled dataset and the real model, ask the question in the web client. The answer lists tracks whose total is 28–30 minutes, with no repeated artist, all played by Asha in the last 30 days. The independent rule check reports pass. The trace shows every tool call.

**Acceptance Scenarios**:

1. **Given** the bundled dataset is loaded, **When** Asha asks the playlist question, **Then** the first thing shown is the playlist itself, each pick shows why it was selected, and a rule-check result is displayed.
2. **Given** a run is in progress, **When** Asha opens its trace, **Then** she sees every tool call so far with its inputs, status (running, succeeded, failed) and a short result or error, updating live.
3. **Given** a comparison question ("Which 5 artists did I play most this month vs last month?"), **When** it is answered, **Then** the values are in a table with labeled columns and units.
4. **Given** the model proposes a track not returned by any tool or breaking the rule, **When** the rule check runs, **Then** the answer is marked as failing the rule with the specific violation, never shown as passing.

---

### User Story 2 - Save a question and run it again from the client or the command line (Priority: P1)

Asha saves her playlist question. A week later, with the web client closed, she runs it from a terminal with `run-question <id>`. The run uses current data and appears in history next to last week's run, and both answers stay viewable.

**Why this priority**: Re-running against changing data is the core promise of the brief, and the CLI path is explicitly graded.

**Independent Test**:
1. Save the question in the client and run it.
2. Close the client.
3. Load the reproducible demo batch of new records.
4. Run `run-question <id>` from a terminal.
5. Reopen the client: two history entries exist with timestamps, statuses, answers and traces. The second reflects the new records.

**Acceptance Scenarios**:

1. **Given** a chat question was asked, **When** Asha saves it, **Then** it appears in her saved questions with an ID.
2. **Given** a saved question and a closed client, **When** `run-question <id>` is executed, **Then** the run completes, the command prints its status and answer, and the run appears in history with its full trace.
3. **Given** the demo batch was added between two runs, **When** both runs are compared in history, **Then** the expected difference (the newly added artist becoming eligible) is visible in the data the second run used.

---

### User Story 3 - Reliable under retries and simultaneous requests (Priority: P1)

Requests can be retried after a dropped connection, duplicated, or fired five at a time from the client and the CLI combined. The system never starts duplicate work for a retried request and never has more than the configured number of model calls in flight. It accepts every request and shows each one's status.

**Why this priority**: Explicitly graded with required automated tests.

**Independent Test**: Automated, credit-free tests with a fake model:
- (a) Two concurrent identical requests produce one run, and a retry returns that run and its result.
- (b) Five distinct requests with the fake model holding calls open: all five are visible, never more than two model calls at once, a third starts when one finishes, and all five complete.

**Acceptance Scenarios**:

1. **Given** a client sent a run request and lost its connection, **When** it retries the same request, **Then** it receives the original run and, once finished, its result. No second run is created.
2. **Given** two copies of the same request arrive at the same moment, **When** both are processed, **Then** exactly one run exists and both callers receive it.
3. **Given** a saved question was run, **When** the user deliberately runs it again, **Then** a new run and a new history entry are created.
4. **Given** the limit is 2 and five distinct requests arrive together, **When** they are processed, **Then** all five are accepted immediately with a visible status, at most two model calls are ever in flight, and all five finish as capacity frees.
5. **Given** the limit is configured to a different value, **When** the service starts, **Then** that value is enforced across client and CLI runs combined.

---

### User Story 4 - Clarification when a field's meaning is ambiguous (Priority: P2)

The track duration column is named `length`, with no unit. Plays have both `played_at` and `logged_at`. When the meaning matters to the answer, the system asks a question that names the field ("Is `tracks.length` in seconds or milliseconds?"), waits for the answer, and then continues. The answer is remembered for that dataset, so saved questions run from the CLI never stop to ask again.

**Why this priority**: Required by the brief. It depends on Story 1's run loop.

**Independent Test**:
1. On a fresh dataset, ask the playlist question: the run pauses with a clarification naming `tracks.length`.
2. Answer it; the run completes correctly.
3. Run the saved question from the CLI: no clarification is asked.

**Acceptance Scenarios**:

1. **Given** no stored meaning for an ambiguous field the answer depends on, **When** a run reaches it, **Then** the run enters a "needs clarification" state with a question naming the field and offering options.
2. **Given** the user answers, **When** the run resumes, **Then** it uses the answer, and the answer is stored for the dataset.
3. **Given** a CLI run needs a clarification that has not been answered, **When** it reaches it, **Then** the run ends with status "needs clarification" and a message telling the user exactly what to answer in the client.

---

### User Story 5 - Attach another dataset, including the reviewer's own, with different field names (Priority: P2)

A reviewer attaches another dataset with one command: either the bundled example (Pagila, a DVD-rental database) or their own PostgreSQL dump. Its tables, fields and types are discovered automatically. Questions about it work without editing code or writing a schema.

**Why this priority**: Required by the brief. Proves nothing is hardcoded.

**Independent Test**: Run the attach command for Pagila, then ask "Which 3 film categories earned the most rental revenue?" The answer is a labeled table with currency units. Separately, attach a small dump with unfamiliar field names (e.g. `performer`, `dur`, `heard_on`) through the same command: discovery finds it, the unit-less `dur` is flagged as ambiguous, and a question about it works with no code edits.

**Acceptance Scenarios**:

1. **Given** the app is running, **When** the attach command is run for Pagila or another dump, **Then** it becomes selectable in the client with its discovered tables and fields.
2. **Given** a dataset whose field names differ from the bundled one, **When** a question is asked, **Then** the answer and any rule check work with no code or configuration edits.
3. **Given** a reviewer's own PostgreSQL dump, **When** they run the attach command with a new name and the file, **Then** it is loaded into its own database, the read-only role can query it, and it appears as a dataset; an existing name or an invalid name is refused with a clear message and nothing is changed.

---

### User Story 6 - A history the user can trust, including after restarts and failures (Priority: P2)

History lists every run, from the client and the CLI, with when it ran, its status, and its answer or a useful failure message. History and traces survive service restarts. A run interrupted by a restart ends with an honest message rather than hanging or silently re-running.

**Why this priority**: Required by the brief and by the design-document questions.

**Independent Test**:
1. Run several questions, including one that fails (e.g. the model provider unavailable).
2. Restart the services: all entries remain.
3. Restart during a run: that run shows "interrupted by a restart" with guidance.

**Acceptance Scenarios**:

1. **Given** completed runs exist, **When** the services restart, **Then** every run, answer and trace is still in history.
2. **Given** a run fails, **When** it appears in history, **Then** its message states what happened, whether an answer was produced, and what to do next. No raw error codes are shown as the headline.
3. **Given** the service restarts during a model call, **When** it comes back, **Then** the run is marked failed ("interrupted by a service restart; no answer was produced; run it again") and no automatic second model call is made.

---

### User Story 7 - One-command start and reproducible demo data (Priority: P3)

From a fresh clone, with the documented prerequisites and `SARVAM_API_KEY` set, one command starts everything and the client is ready to open. A documented command adds the reproducible demo batch.

**Why this priority**: Packaging. Needed for review, but it doesn't add product behaviour.

**Independent Test**: On a clean machine, clone, create `.env`, run the single start command, open the printed URL, and ask a question. Then run the batch command and confirm the new artist exists.

**Acceptance Scenarios**:

1. **Given** a fresh clone with `.env` in place, **When** the start command runs, **Then** the database is created and seeded once, and the client loads at the documented URL.
2. **Given** a running system, **When** it restarts, **Then** the bundled dataset is not loaded a second time.

### User Story 8 - Follow-up questions in a chat thread (Priority: P2, added 2026-12-20, D62)

The answer appears in a chat. The user asks a follow-up ("And last week?") in the same thread, and the model answers it knowing the earlier questions and answers. "New chat" starts over, on any dataset.

**Why this priority**: The brief says "chat app" three times; a rereading of it on 2026-12-20 showed that single questions don't meet that.

**Independent Test**: Ask a question, then a follow-up that only makes sense in context; check that the follow-up is answered in context, that the thread shows both turns with their traces, and that a new question is refused while the last turn is unfinished.

**Acceptance Scenarios**:

1. **Given** a finished answer, **When** the user asks a follow-up, **Then** it becomes the next turn of the same conversation, on the same dataset, and the model sees the earlier turns' questions and answers (not their queries).
2. **Given** a turn still running or waiting for a clarification answer, **When** another question is sent to that conversation, **Then** it is refused, and a retry of the request that made the running turn still gets that turn back.
3. **Given** a follow-up, **When** it finishes, **Then** it is not checked against a rule (only a saved question's run is), and the page says so where the first turn had a rule.

### Edge Cases

- A question unrelated to the dataset ("what time is the match?"): the system declines briefly and says what it can answer. No tool loop.
- The model returns malformed tool calls or raw tool-call text: the step is recorded as failed with a clear message. The run fails gracefully if it can't recover within the step limit.
- The model writes SQL with an error or the wrong dialect: the database error is returned to the model as the tool result so it can correct itself, within the step limit.
- A query would return huge results or run long: results are capped, and queries time out with a clear tool error.
- Any non-read statement, or several statements: rejected before execution, with the rejection shown in the trace.
- The provider rate-limits (429) or is overloaded (5xx): retried with capped, jittered backoff, and the trace shows the waiting. A quota-exhausted error (402) fails immediately with "out of model credits".
- The same idempotency key with a different request body: rejected as a client error, with no run created.
- A run exceeds the maximum number of steps: it ends with "couldn't finish within N steps" and its partial trace.
- No valid answer exists under the rule (e.g. too few distinct artists): the answer says so plainly, with the reason. It does not return a rule-breaking playlist.
- A clarification is never answered: the run stays in "needs clarification" and doesn't hold any model capacity.
- Credentials appearing in an error or tool output: redacted before storage and display.

## Requirements *(mandatory)*

### Functional Requirements

**Datasets and discovery**
- **FR-001**: System MUST use exactly one database technology for datasets.
- **FR-002**: System MUST bundle a shareable dataset of at least 1,000 records and load it automatically on first startup only.
- **FR-003**: System MUST provide a command that attaches any further dataset in the same technology, given a name and a PostgreSQL dump file, so people can connect the app to their own data. Pagila is the bundled example. The command MUST validate the name, refuse to overwrite an existing dataset, load all-or-nothing, and grant the read-only role access.
- **FR-004**: System MUST discover each dataset's tables, fields and type information automatically, including sample values to help interpret fields.
- **FR-005**: System MUST work with datasets whose field names differ from the bundled one, without code edits or user-written schemas.
- **FR-006**: System MUST ask the user for clarification when an answer depends on a field whose meaning is ambiguous. The question MUST name the field. The answer MUST be stored per dataset and reused by later runs.

**Chat, tools and model**
- **FR-007**: System MUST provide one web frontend for chatting, saving questions, and viewing history and traces.
- **FR-008**: System MUST expose dataset access only as read-only tools through an MCP server.
- **FR-009**: System MUST use DeepSeek V4.1 Flash via Sarvam Token Factory to select tools and compose answers from tool results.
- **FR-010**: System MUST enforce read-only access independently of the model: read-only credentials, single-statement read queries only, statement timeouts and result caps.
- **FR-011**: System MUST bound each run by a maximum number of model steps.

**Results and trace**
- **FR-012**: Answers MUST lead with the result.
- **FR-013**: Comparison answers MUST present labeled values with units in a table or chart.
- **FR-014**: Recommendation answers MUST show what was selected and why.
- **FR-015**: For questions carrying a rule, the system MUST check the final answer against the database independently of the model and display the outcome, including specific violations.
- **FR-016**: During a run, users MUST be able to inspect each tool call's relevant inputs, status and a short result or error, updated live.
- **FR-017**: The trace MUST be stored and viewable from history for both client-started and CLI-started runs.
- **FR-018**: System MUST redact credentials from all traces, messages and stored records.

**Saved questions and CLI**
- **FR-019**: Users MUST be able to save a question from the chat frontend and run saved questions from it.
- **FR-020**: System MUST provide a CLI command `run-question <id>` that runs a saved question through the same backend while no frontend is open, prints progress and the outcome, and recovers its run if its connection drops.
- **FR-021**: System MUST provide CLI commands to list runs and show a run's status, answer and trace.

**History**
- **FR-022**: History MUST show, for every run, when it happened, its status, and its answer or a useful failure message.
- **FR-023**: Each run MUST execute against the dataset's current data. Answers MUST NOT be cached between runs.
- **FR-024**: History, answers and traces MUST persist across service restarts.
- **FR-025**: Runs interrupted by a restart MUST be marked failed with an explanatory message and MUST NOT be automatically re-executed.

**Retries and concurrency**
- **FR-026**: Run creation MUST be idempotent per client-supplied key: a retry returns the original run and its result; concurrent duplicates resolve to a single run.
- **FR-027**: Reusing a key with a different request MUST be rejected without creating a run.
- **FR-028**: A deliberate re-run of a saved question MUST create a new run and history entry.
- **FR-029**: Per running service instance, at most N model calls MUST be in flight across client and CLI combined. N defaults to 2 and is configurable.
- **FR-030**: Requests beyond capacity MUST be accepted immediately, show a visible queued or waiting status, and complete as capacity frees.
- **FR-031**: Provider refusals (rate limit, overload) and failures to connect MUST be retried with capped, jittered backoff. A failure after the request may have reached the provider (a timeout, a gateway timeout, a lost reply) MUST NOT be retried, since it may have been billed (D64). Non-retryable errors MUST fail the run with a specific message.

**Packaging and demo**
- **FR-032**: The backend MUST run under Docker Compose. With documented prerequisites and `SARVAM_API_KEY` set, one command from a fresh clone MUST start all services and serve the client.
- **FR-033**: System MUST provide a command that adds a small, reproducible batch of records for the demo.
- **FR-034**: The automated test suite MUST run with one documented command, without network access to the model provider or credits, and MUST cover the dataset rule, duplicate requests and the concurrency limit as specified in User Story 3.

#### Follow-up questions (added 2026-12-20, D62)

- **FR-035**: Every run MUST belong to a conversation on one dataset. A question without a conversation, and every saved-question run, MUST start a new one.
- **FR-036**: A follow-up MUST be refused while the conversation's last turn is unfinished; a retry with the same key MUST still return its original run.
- **FR-037**: A follow-up's first model message MUST carry the earlier turns' questions and short answers (at most 10 turns, provisional), never their tool calls or results.
- **FR-038**: Follow-ups are not rule-checked (a known limitation, see D62 and the README).

### Key Entities

- **Dataset**: a connected collection of tables. Name, status, discovered profile.
- **Dataset profile**: the discovered tables, fields, types, row counts and sample values. Refreshed on attach or when the structure changes.
- **Field clarification**: the user's stated meaning for an ambiguous field in one dataset (e.g. `tracks.length` = milliseconds).
- **Saved question**: question text, target dataset, optional rule. Has an ID used by the CLI.
- **Run**: one execution of a question. Idempotency key, origin (client or CLI), saved-question link, status (queued, running, waiting for model capacity, needs clarification, succeeded, failed), timestamps, answer, rule-check outcome, failure message.
- **Trace event**: an ordered, persisted step of a run (model call started/finished, tool call with inputs, status, short result or error, waiting, clarification). Credentials redacted.
- **Answer**: the structured result. Headline, kind (comparison, recommendation, other), labeled values with units, selections with reasons, and the field mapping used.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: For the demo playlist question on the bundled dataset, 9 of 10 runs produce an answer that passes the independent rule check, or say plainly why none exists.
- **SC-002**: A reviewer starts the system from a fresh clone with one command and asks their first question within 10 minutes, following only the README.
- **SC-003**: The automated suite passes with no API key and no network access to the model provider, in under 2 minutes.
- **SC-004**: In the concurrency test, 5 of 5 runs are visible immediately, another model call starts when a held call finishes, the peak of simultaneous model calls is exactly the configured limit (2), and 5 of 5 complete.
- **SC-005**: In the duplicate-request test, 2 concurrent identical requests and 1 retry produce exactly 1 run.
- **SC-006**: 100% of runs, including CLI runs, have a viewable trace in history after a restart.
- **SC-007**: 0 credentials appear in any stored trace, answer or message (checked by an automated test that plants a fake secret).
- **SC-008**: The first trace step of a run appears in the client within 2 seconds of submitting, when model capacity is free.
- **SC-009**: Every failure state shown to users states what happened, whether an answer was produced, and the next step (checked for each defined failure type).

## Assumptions

- Single user, running locally. No accounts or authentication. The reviewer runs it on their own machine with their own key.
- The bundled dataset is synthetic (generated with a fixed seed) and redistributable. Times are relative to load time, so "the last 30 days" always has data.
- The playlist rule's bounds (28–30 minutes) are inclusive and stated in the saved question's text.
- The bundled example of an attachable dataset is Pagila v3.1.0, pinned because later versions need newer database features. Reviewers can attach their own PostgreSQL dumps with the same command. Other formats (CSV, other databases) are out of scope: the brief asks for one technology.
- Brief-mandated technology choices (one database technology, an MCP server, DeepSeek V4.1 Flash via Sarvam, Docker Compose) are constraints, not implementation preferences.
- One running service instance. A limit shared across several instances is out of scope.
- Out of scope: user accounts and per-user quotas, answer caching, metrics dashboards, mobile or desktop clients, write access to datasets.
