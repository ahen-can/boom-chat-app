# MCP tools contract (server `boom-data`, streamable HTTP at `http://mcp:8001/mcp`)

All tools are annotated `readOnlyHint: true`. Enforcement is in the database role and the transaction, not in the annotation.

| Tool | Input | Output |
|---|---|---|
| `list_datasets` | – | `[{name, database}]` for databases named `ds_*` that `reader` can connect to |
| `list_tables` | `{dataset}` | `[{table, row_count_estimate, columns:[{name, type}]}]` |
| `describe_table` | `{dataset, table}` | `{table, columns:[{name, type, nullable, samples:[≤5 distinct non-null]}], row_count}` |
| `run_query` | `{dataset, sql}` (PostgreSQL 16 dialect) | `{columns:[...], rows:[[...]], row_count, truncated: bool, ms}` |

**`run_query` rules:**
- sqlglot parses `sql`; exactly one statement, a SELECT, UNION of SELECTs, or WITH … SELECT. Otherwise the tool error `only a single read-only SELECT is allowed`.
- Runs as role `reader` inside `BEGIN READ ONLY; SET LOCAL statement_timeout='5s'`. At most 200 rows are returned, with `truncated: true` beyond that.
- Errors (syntax, timeout, permission) come back as tool errors with the Postgres message. Connection strings are never included.
