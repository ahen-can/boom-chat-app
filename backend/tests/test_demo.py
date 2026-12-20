"""The scripted demo (demo/scripted.py) stays honest: its answers, built from the real data,
get the outcomes it promises from the real MCP server and the real rule check.

Needs the Compose stack: `docker compose run --rm backend pytest tests/test_demo.py`
"""

import importlib.util
import os
from pathlib import Path

import psycopg
import pytest

from fakes import FakeModel
from harness import running_app

pytestmark = pytest.mark.skipif(not ({"APP_DSN", "MCP_URL", "READER_DSN_TEMPLATE"} <= set(os.environ)),
                                reason="needs the Compose stack")

_spec = importlib.util.spec_from_file_location("scripted", Path(__file__).parent.parent / "demo" / "scripted.py")
scripted = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scripted)


async def test_the_demo_runs_end_as_it_says(fresh_schema):
    s = await scripted.build_scripts()
    model = FakeModel(s["playlist"] + s["broken"] + s["comparison"] + s["follow_up"] + s["clarify"])
    async with running_app(model, schema=fresh_schema, tools="real") as (client, _):
        made = await scripted.make_runs(client, model, live=False)
        runs = {name: (await client.get(f"/api/runs/{run_id}")).json() for name, run_id in made}
    assert runs["rule check passes"]["status"] == "succeeded"
    assert runs["rule check passes"]["rule_check"]["passed"] is True
    failed = runs["rule check fails"]
    assert failed["status"] == "succeeded_rule_failed"
    assert any("artist" in v for v in failed["rule_check"]["violations"]), failed["rule_check"]["violations"]
    assert runs["asks the user"]["status"] == "needs_clarification"
    table = runs["comparison"]["answer"]["table"]
    # Every play, read live: the demo batch adds 40 (6,005 -> 6,045).
    async with await psycopg.AsyncConnection.connect(os.environ["READER_DSN_TEMPLATE"].format(db="ds_music")) as conn:
        plays = (await (await conn.execute("SELECT count(*) FROM plays")).fetchone())[0]
    assert runs["comparison"]["status"] == "succeeded" and sum(r[1] for r in table["rows"]) == plays
    # The follow-up (D62): the next turn of the same chat, counting Asha's plays only.
    follow = runs["follow-up"]
    assert follow["conversation_id"] == runs["comparison"]["conversation_id"] and follow["turn"] == 2
    assert follow["answer"]["standalone_question"]
    async with await psycopg.AsyncConnection.connect(os.environ["READER_DSN_TEMPLATE"].format(db="ds_music")) as conn:
        asha = (await (await conn.execute("SELECT count(*) FROM plays WHERE listener_id = 1")).fetchone())[0]
    assert sum(r[1] for r in follow["answer"]["table"]["rows"]) == asha
