"""The app database: a connection pool and the schema setup.

A pool keeps a few connections open and lends them out, because opening a new
Postgres connection for every request is slow. `apply_schema` runs schema.sql,
which is safe to run on every start.

Manual use (inside the backend container):  python -m app.db
"""

from __future__ import annotations

import asyncio
from importlib import resources

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

SCHEMA_SQL = resources.files("app").joinpath("schema.sql").read_text(encoding="utf-8")

# Two concurrent starts (unlikely with one instance, but cheap to prevent) must not both
# create tables at once. A transaction-scoped advisory lock serialises them.
_SCHEMA_LOCK_ID = 7_310_001


def make_pool(dsn: str, *, min_size: int = 1, max_size: int = 10, **kwargs) -> AsyncConnectionPool:
    """Create (but don't open) the pool. Rows come back as dicts."""
    return AsyncConnectionPool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        open=False,
        kwargs={"row_factory": dict_row, **kwargs},
    )


async def apply_schema(conn: AsyncConnection) -> None:
    """Create any missing tables and seed rows, in one transaction."""
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK_ID,))
        await conn.execute(SCHEMA_SQL)


async def _main() -> None:
    from app.config import load_settings

    settings = load_settings()
    async with await AsyncConnection.connect(settings.app_dsn, row_factory=dict_row) as conn:
        await apply_schema(conn)
        cur = await conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() ORDER BY table_name"
        )
        tables = [r["table_name"] for r in await cur.fetchall()]
    print("schema applied; tables:", ", ".join(tables))


if __name__ == "__main__":
    asyncio.run(_main())
