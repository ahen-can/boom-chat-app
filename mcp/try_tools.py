"""Connect to the MCP server the way the backend will, list its tools and call each one.

Run it inside Compose:  docker compose exec mcp python try_tools.py
"""

import json
import os

import anyio
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

URL = os.environ.get("MCP_URL", "http://localhost:8001/mcp")


def show(title, result):
    print(f"\n=== {title}  (isError={result.is_error})")
    data = result.structured_content if result.structured_content is not None else [
        c.text for c in result.content if hasattr(c, "text")
    ]
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]  # list results are wrapped as {"result": [...]}
    items = data if isinstance(data, list) else [data]
    for item in items:
        text = json.dumps(item, default=str)
        print("  " + (text if len(text) <= 400 else text[:400] + " …"))


async def main():
    async with streamable_http_client(URL) as (read, write, *_):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("Tools offered by the server:")
            for t in tools.tools:
                ro = t.annotations.read_only_hint if t.annotations else None
                # Python attribute: read_only_hint. On the wire (MCP JSON) it is "readOnlyHint".
                print(f"  - {t.name}  read-only hint: {ro}")
            show("list_datasets", await session.call_tool("list_datasets", {}))
            show("list_tables music", await session.call_tool("list_tables", {"dataset": "music"}))
            show("describe_table tracks", await session.call_tool("describe_table", {"dataset": "music", "table": "tracks"}))
            show("run_query (a read)", await session.call_tool("run_query", {
                "dataset": "music",
                "sql": "select a.name, count(*) as plays from plays p join tracks t on t.id = p.track_id "
                       "join artists a on a.id = t.artist_id where p.listener_id = 1 "
                       "group by a.name order by plays desc limit 5"}))
            show("run_query (a write: should be refused)", await session.call_tool("run_query", {
                "dataset": "music", "sql": "delete from plays"}))


anyio.run(main)
