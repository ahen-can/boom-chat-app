"""The app's dataset list follows what the MCP server can read (D60).

attach-dataset.sh creates ds_<name> in the db container and never contacts the backend.
The backend learns about it from the MCP server's list_datasets: when the datasets are
listed, and when a run or a saved question names a dataset it doesn't know. A dataset the
MCP server no longer lists stays in the table as `missing` (old runs still name it) and
can't be asked about.
"""

import uuid

from fakes import FakeMcp, FakeModel, answer_reply
from harness import running_app, wait_for_status

MUSIC = {"name": "music", "database": "ds_music", "title": None}
OWN = {"name": "own", "database": "ds_own", "title": "My shop"}


def by_name(listing):
    return {d["name"]: d for d in listing}


async def test_a_dataset_the_mcp_server_lists_appears_with_its_title(fresh_schema):
    mcp = FakeMcp({"list_datasets": [MUSIC, OWN, {"name": "bare", "database": "ds_bare", "title": None}]})
    async with running_app(FakeModel([]), schema=fresh_schema, tools=mcp) as (client, app):
        listed = by_name((await client.get("/api/datasets")).json())
    assert listed["own"]["title"] == "My shop" and listed["own"]["status"] == "ready"
    assert listed["bare"]["title"] == "bare"                          # no comment: the name
    assert listed["music"]["title"] == "Listening history (bundled)"  # the seeded title is kept


async def test_a_dataset_that_disappears_is_missing_and_comes_back_when_listed_again(fresh_schema):
    mcp = FakeMcp({"list_datasets": [MUSIC, OWN]})
    async with running_app(FakeModel([]), schema=fresh_schema, tools=mcp) as (client, app):
        await client.get("/api/datasets")
        mcp.results["list_datasets"] = [MUSIC]
        assert by_name((await client.get("/api/datasets")).json())["own"]["status"] == "missing"
        mcp.results["list_datasets"] = [MUSIC, OWN]
        assert by_name((await client.get("/api/datasets")).json())["own"]["status"] == "ready"


async def test_the_list_is_still_served_when_the_mcp_server_is_down(fresh_schema):
    async with running_app(FakeModel([]), schema=fresh_schema, tools=FakeMcp(unavailable=True)) as (client, app):
        r = await client.get("/api/datasets")
    assert r.status_code == 200 and "music" in by_name(r.json())


async def test_a_run_on_a_dataset_only_the_mcp_server_knows_is_accepted(fresh_schema):
    mcp = FakeMcp({"list_datasets": [MUSIC, OWN]})
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema, tools=mcp) as (client, app):
        r = await client.post("/api/runs", json={"question": "q", "dataset": "own", "origin": "web"},
                              headers={"Idempotency-Key": str(uuid.uuid4())})
        assert r.status_code == 202, r.text
        await wait_for_status(client, r.json()["id"])


async def test_unknown_and_missing_datasets_are_refused_for_runs_and_saved_questions(fresh_schema):
    mcp = FakeMcp({"list_datasets": [MUSIC, OWN]})
    async with running_app(FakeModel([]), schema=fresh_schema, tools=mcp) as (client, app):
        await client.get("/api/datasets")
        mcp.results["list_datasets"] = [MUSIC]  # ds_own was dropped
        for dataset in ("nope", "own"):
            r = await client.post("/api/runs", json={"question": "q", "dataset": dataset, "origin": "web"},
                                  headers={"Idempotency-Key": str(uuid.uuid4())})
            assert r.status_code == 422 and r.json()["error"] == "unknown_dataset", (dataset, r.text)
            r = await client.post("/api/questions", json={"text": "q", "dataset": dataset})
            assert r.status_code == 422 and r.json()["error"] == "unknown_dataset", (dataset, r.text)


async def test_a_profile_with_stale_flags_is_rewritten_even_if_the_structure_is_the_same(fresh_schema):
    """D61 changed the flag rules without changing any table, so the fingerprint alone
    would keep the old flags forever."""
    from psycopg.types.json import Jsonb
    from app.agent.prompts import load_schema
    from app.datasets.profile import fingerprint
    mcp = FakeMcp()
    tables = await load_schema(mcp, "music")
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema, tools=mcp) as (client, app):
        async with app.state.ctx.pool.connection() as conn:
            await conn.execute("INSERT INTO dataset_profiles (dataset, fingerprint, profile) VALUES ('music', %s, %s)",
                               (fingerprint(tables), Jsonb({"ambiguous_fields": [{"field": "old.flag", "kind": "unit",
                                                                                   "reason": "stale"}]})))
        r = await client.post("/api/runs", json={"question": "q", "dataset": "music", "origin": "web"},
                              headers={"Idempotency-Key": str(uuid.uuid4())})
        await wait_for_status(client, r.json()["id"])
        listed = by_name((await client.get("/api/datasets")).json())
    assert [f["field"] for f in listed["music"]["ambiguous_fields"]] == ["tracks.length"]
