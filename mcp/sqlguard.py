"""SQL guard: accept exactly one read-only SELECT, reject everything else.

This is one layer of several. The database role `reader` can only SELECT, its sessions
are read-only by default, and the server runs each query in a READ ONLY transaction
with a timeout. The guard exists so that:
  * the model gets a clear, actionable error instead of a raw Postgres one, and
  * a misconfigured grant alone is not enough to let a write through.

How it works: sqlglot parses the text into a tree of expressions (a parse tree). We
check the tree's shape, not the raw text, so comments, odd spacing or capitals don't
fool it.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

REJECTED = "only a single read-only SELECT is allowed"

# Statement or clause types that write, change settings, lock rows or run arbitrary commands.
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Copy,
    exp.Command,  # anything sqlglot can't model: SET, EXPLAIN ANALYZE, VACUUM, DO, ...
    exp.Into,  # SELECT ... INTO new_table creates a table
    exp.Lock,  # SELECT ... FOR UPDATE / FOR SHARE takes row locks
)

# Functions that are plain SELECTs but change session state, touch the server's files,
# signal other sessions or take locks. `set_config` could switch off the statement timeout.
_FORBIDDEN_FUNCTIONS = frozenset(
    {
        "set_config",
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "lo_import",
        "lo_export",
        "lo_get",
        "dblink",
        "dblink_exec",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_advisory_lock",
        "pg_advisory_xact_lock",
        "pg_try_advisory_lock",
        "pg_try_advisory_xact_lock",
        "txid_current",
        "nextval",
        "setval",
    }
)


class GuardError(ValueError):
    """The SQL was rejected. The message is safe to show to the model."""


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def check_select(sql: str) -> str:
    """Return the SQL unchanged if it is one read-only SELECT; raise GuardError otherwise."""
    if not sql or not sql.strip():
        raise GuardError(f"{REJECTED}: the query is empty")

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except ParseError as e:
        first = e.errors[0]["description"] if e.errors else "syntax error"
        raise GuardError(f"could not parse the query as PostgreSQL ({first})") from None

    if len(statements) != 1:
        raise GuardError(f"{REJECTED}: found {len(statements)} statements; send exactly one")

    root = statements[0]
    if not isinstance(root, (exp.Select, exp.SetOperation)):
        raise GuardError(f"{REJECTED}: got a {type(root).__name__.upper()} statement")

    for node in root.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise GuardError(f"{REJECTED}: {type(node).__name__.upper()} is not permitted")
        if isinstance(node, exp.Func) and _function_name(node) in _FORBIDDEN_FUNCTIONS:
            raise GuardError(f"{REJECTED}: the function {_function_name(node)}() is not permitted")

    return sql
