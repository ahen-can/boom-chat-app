"""boom-data: a read-only MCP server over the Postgres dataset databases.

Four tools: list_datasets, list_tables, describe_table, run_query.

Every connection logs in as the `reader` role (SELECT only, read-only sessions,
5 s timeout). Each tool also opens its own READ ONLY transaction. The server never
holds the app database's credentials or the superuser's.

Transport: MCP "streamable HTTP" at http://mcp:8001/mcp, stateless, JSON responses.
"""

from __future__ import annotations

import datetime as dt
import decimal
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import psycopg
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from psycopg import sql

from sqlguard import GuardError, check_select

READER_DSN_TEMPLATE = os.environ.get(
    "READER_DSN_TEMPLATE", "postgresql://reader:reader@localhost:5432/{db}"
)
DATASET_PREFIX = "ds_"
MAX_ROWS = 200
STATEMENT_TIMEOUT = "5s"
SAMPLE_VALUES = 5
SAMPLE_MAX_CHARS = 80

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

mcp = MCPServer(
    "boom-data",
    instructions=(
        "Read-only access to PostgreSQL 16 datasets. Start with list_datasets, then "
        "list_tables and describe_table to learn the schema, then run_query with one SELECT "
        "in PostgreSQL syntax."
    ),
)


# ---------------------------------------------------------------- helpers

def _dsn(database: str) -> str:
    return READER_DSN_TEMPLATE.format(db=database)


@asynccontextmanager
async def _read_only(database: str) -> AsyncIterator[psycopg.AsyncConnection]:
    """A reader connection with one READ ONLY transaction and a statement timeout."""
    try:
        conn = await psycopg.AsyncConnection.connect(_dsn(database), connect_timeout=5)
    except psycopg.OperationalError:
        # The driver's message includes host names and user names; never pass it on.
        raise ToolError(f"could not connect to the dataset database '{database}'") from None
    try:
        await conn.set_read_only(True)  # psycopg then starts transactions with BEGIN READ ONLY
        async with conn.transaction():
            await conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
            yield conn
    finally:
        await conn.close()


def _pg_error(e: psycopg.Error) -> ToolError:
    """Turn a Postgres error into a tool error with only the server's own message."""
    diag = getattr(e, "diag", None)
    primary = getattr(diag, "message_primary", None) or type(e).__name__
    hint = getattr(diag, "message_hint", None)
    if isinstance(e, psycopg.errors.QueryCanceled):
        primary = f"query cancelled after {STATEMENT_TIMEOUT} (statement timeout); simplify it or add filters"
    return ToolError(f"{primary}" + (f" (hint: {hint})" if hint else ""))


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return f"{v.total_seconds()} seconds"
    if isinstance(v, (uuid.UUID, bytes, memoryview)):
        return str(v) if not isinstance(v, (bytes, memoryview)) else f"<{len(bytes(v))} bytes>"
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    return str(v)


async def _dataset_names() -> dict[str, str]:
    """{dataset name: database name} for every ds_* database that reader may connect to."""
    return {name: db for name, (db, _) in (await _datasets()).items()}


async def _datasets() -> dict[str, tuple[str, str | None]]:
    """{dataset name: (database name, title)}; the title is the database comment (D60)."""
    async with _read_only("postgres") as conn:
        cur = await conn.execute(
            """
            SELECT datname, shobj_description(oid, 'pg_database') FROM pg_database
            WHERE datname LIKE 'ds\\_%' AND NOT datistemplate
              AND has_database_privilege(datname, 'CONNECT')
            ORDER BY datname
            """
        )
        rows = await cur.fetchall()
    return {r[0][len(DATASET_PREFIX):]: (r[0], r[1]) for r in rows}


async def _database_for(dataset: str) -> str:
    names = await _dataset_names()
    if dataset not in names:
        known = ", ".join(sorted(names)) or "none"
        raise ToolError(f"unknown dataset '{dataset}'; available: {known}")
    return names[dataset]


_TABLES_SQL = """
SELECT c.table_schema, c.table_name, c.column_name, c.data_type, c.is_nullable, t.table_type
FROM information_schema.columns c
JOIN information_schema.tables t
  ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
  AND t.table_type IN ('BASE TABLE', 'VIEW')
  -- D61: leave out the pieces of a partitioned table; its parent holds all their rows.
  AND NOT EXISTS (SELECT 1 FROM pg_class pc JOIN pg_namespace pn ON pn.oid = pc.relnamespace
                  WHERE pn.nspname = c.table_schema AND pc.relname = c.table_name AND pc.relispartition)
  AND has_table_privilege(quote_ident(c.table_schema) || '.' || quote_ident(c.table_name), 'SELECT')
ORDER BY c.table_schema, c.table_name, c.ordinal_position
"""


def _display_name(schema: str, table: str) -> str:
    return table if schema == "public" else f"{schema}.{table}"


async def _tables(conn: psycopg.AsyncConnection) -> dict[str, dict[str, Any]]:
    cur = await conn.execute(_TABLES_SQL)
    tables: dict[str, dict[str, Any]] = {}
    for schema, table, column, dtype, nullable, ttype in await cur.fetchall():
        t = tables.setdefault(
            _display_name(schema, table),
            {"schema": schema, "table": table, "kind": "view" if ttype == "VIEW" else "table", "columns": []},
        )
        t["columns"].append({"name": column, "type": dtype, "nullable": nullable == "YES"})
    return tables


async def _row_count(conn: psycopg.AsyncConnection, schema: str, table: str) -> int:
    cur = await conn.execute(
        sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))
    )
    return (await cur.fetchone())[0]


_FOREIGN_KEYS_SQL = """
SELECT a.attname, fn.nspname, fc.relname, fa.attname
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_class fc ON fc.oid = con.confrelid
JOIN pg_namespace fn ON fn.oid = fc.relnamespace
CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS k(src, dst)
JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.src
JOIN pg_attribute fa ON fa.attrelid = con.confrelid AND fa.attnum = k.dst
WHERE con.contype = 'f' AND n.nspname = %s AND c.relname = %s
ORDER BY a.attnum
"""


# ---------------------------------------------------------------- tools

@mcp.tool(annotations=READ_ONLY)
async def list_datasets() -> list[dict[str, str | None]]:
    """List the datasets you can query. Each dataset is a separate PostgreSQL database."""
    return [{"name": name, "database": db, "title": title} for name, (db, title) in (await _datasets()).items()]


@mcp.tool(annotations=READ_ONLY)
async def list_tables(dataset: str) -> list[dict[str, Any]]:
    """List a dataset's tables and views with their kind, row counts, column names and types.

    The monthly (or other) pieces of a partitioned table are left out: query the table itself.

    Use describe_table next for sample values and foreign keys before writing a query.
    """
    database = await _database_for(dataset)
    try:
        async with _read_only(database) as conn:
            tables = await _tables(conn)
            out = []
            for name, t in tables.items():
                out.append(
                    {
                        "table": name,
                        "kind": t["kind"],
                        "row_count": await _row_count(conn, t["schema"], t["table"]),
                        "columns": [{"name": c["name"], "type": c["type"]} for c in t["columns"]],
                    }
                )
            return out
    except psycopg.Error as e:
        raise _pg_error(e) from None


@mcp.tool(annotations=READ_ONLY)
async def describe_table(dataset: str, table: str) -> dict[str, Any]:
    """Describe one table: each column's type, whether it can be null, and up to 5 distinct
    sample values, plus the table's foreign keys and row count.

    Samples help interpret a column, for example whether a number is seconds or milliseconds.
    Units are not stored in the database: if a column's meaning or unit is unclear, say so.
    """
    database = await _database_for(dataset)
    try:
        async with _read_only(database) as conn:
            tables = await _tables(conn)
            if table not in tables:
                known = ", ".join(sorted(tables)) or "none"
                raise ToolError(f"unknown table '{table}' in dataset '{dataset}'; tables: {known}")
            t = tables[table]
            ident = sql.Identifier(t["schema"], t["table"])
            columns = []
            for c in t["columns"]:
                col = sql.Identifier(c["name"])
                cur = await conn.execute(
                    sql.SQL("SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL LIMIT {n}").format(
                        c=col, t=ident, n=sql.Literal(SAMPLE_VALUES)
                    )
                )
                samples = []
                for (v,) in await cur.fetchall():
                    v = _jsonable(v)
                    if isinstance(v, str) and len(v) > SAMPLE_MAX_CHARS:
                        v = v[:SAMPLE_MAX_CHARS] + "…"
                    samples.append(v)
                columns.append({**c, "samples": samples})
            cur = await conn.execute(_FOREIGN_KEYS_SQL, (t["schema"], t["table"]))
            fks = [
                {"column": col, "references": f"{_display_name(fs, ft)}.{fcol}"}
                for col, fs, ft, fcol in await cur.fetchall()
            ]
            return {
                "table": table,
                "row_count": await _row_count(conn, t["schema"], t["table"]),
                "columns": columns,
                "foreign_keys": fks,
            }
    except psycopg.Error as e:
        raise _pg_error(e) from None


async def execute_query(dataset: str, query: str, *, guard: bool = True) -> dict[str, Any]:
    """The body of run_query. `guard=False` exists only so tests can prove that the
    database refuses writes on its own."""
    if guard:
        try:
            check_select(query)
        except GuardError as e:
            raise ToolError(str(e)) from None
    database = await _database_for(dataset)
    started = time.perf_counter()
    try:
        async with _read_only(database) as conn:
            cur = await conn.execute(query)
            if cur.description is None:
                raise ToolError("the statement returned no rows to read")
            columns = [d.name for d in cur.description]
            rows = await cur.fetchmany(MAX_ROWS + 1)
    except psycopg.Error as e:
        raise _pg_error(e) from None
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    return {
        "columns": columns,
        "rows": [[_jsonable(v) for v in r] for r in rows],
        "row_count": len(rows),
        "truncated": truncated,
        "ms": round((time.perf_counter() - started) * 1000),
    }


@mcp.tool(annotations=READ_ONLY)
async def run_query(dataset: str, sql: str) -> dict[str, Any]:
    """Run ONE read-only SELECT (PostgreSQL 16 syntax) against a dataset.

    Returns column names and at most 200 rows; `truncated` is true if there were more,
    so aggregate or filter in SQL instead of reading raw rows. Writes, multiple statements
    and settings changes are rejected. Queries are cancelled after 5 seconds.
    """
    return await execute_query(dataset, sql)


# ---------------------------------------------------------------- entry point

def _transport_security() -> TransportSecuritySettings:
    # DNS-rebinding protection checks the Host header. Allow the Compose service name
    # and local access; the port is not published outside Docker's network.
    hosts = os.environ.get("MCP_ALLOWED_HOSTS", "mcp:8001,localhost:8001,127.0.0.1:8001")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[h.strip() for h in hosts.split(",") if h.strip()],
        allowed_origins=[],
    )


if __name__ == "__main__":
    import anyio

    anyio.run(
        lambda: mcp.run_streamable_http_async(
            host="0.0.0.0",
            port=int(os.environ.get("MCP_PORT", "8001")),
            stateless_http=True,
            json_response=True,
            transport_security=_transport_security(),
        )
    )
