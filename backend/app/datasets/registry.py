"""The app's list of datasets follows what the MCP server can read (D60).

db/admin/attach-dataset.sh creates ds_<name> and stores its title as the database comment,
without contacting the backend. The MCP server lists every ds_* database that `reader` may
connect to, with that comment. `sync` copies the list into the `datasets` table: new
datasets are added as `ready`, and ones no longer listed become `missing` (old runs still
name them, so the row stays).
"""

from __future__ import annotations

import logging
from typing import Any


log = logging.getLogger(__name__)


async def sync(pool: Any, tools_factory: Any) -> bool:
    """Returns False if the MCP server couldn't be asked; the table is then left as it is,
    so the page and the checks keep working from what was known."""
    try:
        async with tools_factory() as tools:
            listed = await tools.call("list_datasets", {})
    except Exception as e:  # unreachable, or an unexpected answer: never break the listing
        log.warning("could not refresh the dataset list from the MCP server: %s", e)
        return False
    names = [d["name"] for d in listed]
    async with pool.connection() as conn, conn.transaction():
        for d in listed:
            # A new dataset takes its comment as the title, or its name; an existing one keeps
            # its title unless the comment gives a new one.
            await conn.execute(
                "INSERT INTO datasets (name, title) VALUES (%(name)s, coalesce(%(title)s, %(name)s)) "
                "ON CONFLICT (name) DO UPDATE SET status = 'ready', title = coalesce(%(title)s, datasets.title)",
                {"name": d["name"], "title": d.get("title") or None})
        await conn.execute("UPDATE datasets SET status = 'missing' WHERE status <> 'missing' AND NOT (name = ANY(%s))",
                           (names,))
    return True


async def is_ready(pool: Any, tools_factory: Any, dataset: str) -> bool:
    """True if runs may use `dataset`. Asks the MCP server only when the table doesn't
    already say `ready`, so an ordinary run costs no extra MCP session."""
    async def ready() -> bool:
        async with pool.connection() as conn:
            row = await (await conn.execute("SELECT status FROM datasets WHERE name = %s", (dataset,))).fetchone()
        return bool(row) and row["status"] == "ready"
    if await ready():
        return True
    return await sync(pool, tools_factory) and await ready()
