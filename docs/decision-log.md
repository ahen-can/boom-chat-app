# Decision log

Every design decision, with the alternatives considered, why we chose what we did, and the source we relied on. Decisions made while planning are written up in full in [`research.md`](../specs/001-chat-over-datasets/research.md) (R1–R13) and only indexed here. Decisions made during the build are recorded here as they happen.

**Raised by** says who brought the decision up: *user* (the engineer) or *agent* (the coding agent, reviewed by the engineer).

## Planning decisions (full write-ups in research.md)

| ID | Decision | Where |
|---|---|---|
| R1 | A hand-written agent loop instead of a framework | research.md R1 |
| R2 | Model behaviour on Sarvam settled by a probe with real calls, not by docs alone | research.md R2 |
| R3 | Structured answers through a local `submit_answer` tool, checked by code | research.md R3 |
| R4 | Idempotency: a client key per click plus a UNIQUE constraint | research.md R4 |
| R5 | One in-process limiter around each model call; queue, never reject | research.md R5 |
| R6 | Restart: fail runs that were mid-call, re-queue runs that hadn't called the model | research.md R6 |
| R7 | Live trace over SSE, replayed from the database | research.md R7 |
| R8 | Discovery from the catalogue plus ambiguity flags | research.md R8 |
| R9 | A catalogue of failure messages | research.md R9 |
| R10 | Layered read-only security | research.md R10 |
| R11 | Postgres, a synthetic music dataset, and Pagila as the second dataset | research.md R11 |
| R12 | Plain HTML/JS frontend served by the backend | research.md R12 |
| R13 | Credit-free tests with a fake model | research.md R13 |

## Build decisions

| ID | Step | Decision | Alternatives considered | Why | Source | Raised by |
|---|---|---|---|---|---|---|
| D1 | Phase 1 | Every Compose setting has a default; only `SARVAM_API_KEY` must be supplied | Require a full `.env` | The brief asks for one command from a fresh clone. The database isn't reachable from outside Docker, so local default passwords are acceptable; the role permissions are what protect the data. | Brief C3; Compose variable interpolation docs, https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/ | agent |
| D2 | Phase 1 | Pin the MCP Python SDK to 2.3.x and use its 2.x API (`MCPServer`) | Pin `mcp<2` and use `FastMCP` from memory | 2.x is current. We checked the installed package and the migration guide before writing code. | https://pypi.org/project/mcp/, https://py.sdk.modelcontextprotocol.io/v2/migration/ | agent |
| D3 | Phase 1 | Vendor Pagila v3.1.0 at a fixed commit, with checksums | Download it at attach time | Reproducible and works offline; a reviewer gets exactly the files we tested. | https://github.com/devrimgunduz/pagila | agent |
| D4 | Phase 1 | The MCP container gets only the `reader` credentials | Give it the app database too | Least privilege: a bug or prompt injection in the tool layer cannot reach history. | Saltzer & Schroeder's least-privilege principle; constitution principle II | agent |
| D5 | Step 2a | Admin commands (`add-batch`, `attach-dataset`) run inside the `db` container | Run them from the backend with the superuser password | The internet-facing backend holds no superuser credential, which shrinks the blast radius. Found while reviewing the Compose file line by line. | Postgres image docs (local socket trust), https://hub.docker.com/_/postgres | **user** |
| D6 | Step 2a | `reader` gets read-only sessions by default and a 5 s timeout at the role level, on top of SELECT-only grants and no CONNECT on `app` | Grants only | Defence in depth: each lock was shown to hold with another switched off. | https://www.postgresql.org/docs/16/sql-alterrole.html, https://www.postgresql.org/docs/16/sql-grant.html | agent |
| D7 | Step 2a | The health check uses TCP (`pg_isready -h 127.0.0.1`) | Plain `pg_isready` | During first-start setup Postgres listens only on a socket, so the plain check can pass before the data is loaded. | https://hub.docker.com/_/postgres ("Initialization scripts") | agent |
| D8 | Step 2b | The SQL guard parses SQL with sqlglot and walks every node | A regex or "starts with SELECT" | A DELETE inside a WITH, `SELECT … INTO` and `FOR UPDATE` all pass a text check. | https://github.com/tobymao/sqlglot | agent |
| D9 | Step 2b | Ban `set_config`, `pg_sleep`, file functions, `nextval` and others inside SELECTs | Rely on grants | `set_config('statement_timeout','0',…)` is a valid SELECT that would switch off the timeout lock. | https://www.postgresql.org/docs/16/functions-admin.html | agent |
| D10 | Step 2b | Foreign keys come from `pg_constraint` | `information_schema.key_column_usage` | `information_schema` hides constraints from roles that don't own the table, so `reader` would see none. | https://www.postgresql.org/docs/16/infoschema-key-column-usage.html | agent |
| D11 | Step 2b | MCP over streamable HTTP, stateless, JSON responses | stdio; stateful sessions | A separate container needs a network transport. Stateless means there is no session to lose when a container restarts. | MCP transports spec, https://modelcontextprotocol.io/specification/2025-11-25/basic/transports | agent |
| D12 | Step 2b | Results capped at 200 rows with a `truncated` flag; exact row counts in `list_tables` | Unlimited rows; estimated counts | Caps protect the model's context and the bill, and the flag tells the model it didn't see everything. The datasets are small, so exact counts are cheap. | Anthropic, "Writing effective tools for agents", https://www.anthropic.com/engineering/writing-tools-for-agents | agent |
| D13 | Step 2c | Saved question #1 names the listener in its text ("I'm Asha (listener handle asha_commutes)…") | Hide the user's identity in backend code | The app has one user and no login. The model has to know who "I" is, and putting it in the question keeps it visible and editable, with no hidden name in code (B5). | Brief B5; spec assumptions (single user) | agent |
| D14 | Step 2c | Runs keep a snapshot of the question, dataset and rule | Join to `saved_questions` at read time | Editing a saved question later must not rewrite history. | data-model.md | agent |
| D15 | Step 2c | The schema is applied on every start with `IF NOT EXISTS` / `ON CONFLICT DO NOTHING`, under an advisory lock | A migration tool (Alembic) | Six tables and one instance don't justify a migration framework (constitution VII, simplicity). The lock makes two simultaneous starts safe. Trade-off: changing an existing column later would need a hand-written migration. | https://www.postgresql.org/docs/16/explicit-locking.html#ADVISORY-LOCKS | agent |
| D16 | Step 2c | Each database test gets a throwaway schema in the `app` database | A separate test database | `app_user` can create schemas in the database it owns but cannot create databases. Tests stay isolated without granting extra rights. | https://www.postgresql.org/docs/16/ddl-schemas.html | agent |
| D17 | Spec correction | The attach command takes any PostgreSQL dump (`attach-dataset.sh <name> <file.sql>`), with `pagila` as a shortcut for the bundled example. It validates the name, refuses an existing dataset, loads all-or-nothing and grants `reader` SELECT. | Pagila only (the earlier spec); CSV import; a UI upload flow | The brief says people "connect to different datasets" and a reviewer "should be able to use different field names". A Pagila-only command would leave a reviewer no way to bring their own data. CSV and other formats are left out: the brief asks for one technology. A command is simpler and safer than a browser upload of SQL that runs as superuser. | The brief (F2, B3, B5); traceability correction log | **user** |
| D18 | Step 2d | Three failure types beyond research R9: `missing_api_key`, `provider_rejected_request` (Sarvam 400/404/422) and `internal_error` (a catch-all for bugs) | Let these fall into a generic error | A reviewer who forgets the key should be told exactly that, not see a 403 or a crash. Every path to `failed` needs a message that passes the four-question test. | Brief B19; Nielsen Norman Group error-message guidelines, https://www.nngroup.com/articles/error-message-guidelines/ | agent |
| D19 | Step 2d | Every message states whether a model call may have been billed | Leave cost out of user messages | The brief asks "could a second paid call occur?". Answering it per failure is honest, and it matches what we know: Sarvam has no request idempotency, and a timed-out call may still be processed and billed. | research.md R6; Sarvam API docs (error codes) | agent |
| D20 | Step 2d | Redaction masks exact known secrets (if at least 8 characters) plus secret-shaped patterns and secret-named fields, at the single point where data is written | Patterns only; masking at display time | Knowing the exact key is the surest catch. Short values like the local default password `app` would mangle ordinary words, and connection-string patterns catch them anyway. Masking before storage means nothing secret is ever at rest in history. | OWASP Logging Cheat Sheet, https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html | agent |
