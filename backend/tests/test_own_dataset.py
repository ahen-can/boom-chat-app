"""Your own dataset, with names the app has never seen (brief B3, B4, B5; T048, D60).

The fixture datasets/fixtures/own-sample.sql has fans/performer/song/heard instead of
listeners/artists/tracks/plays, and `song.dur` is a length in seconds with no unit in its
name. It is attached with db/admin/attach-dataset.sh, which runs in the db container, so
this test needs it attached first. Run it all with:

    bash scripts/test-own-dataset.sh

which attaches the fixture under a throwaway name, runs this file with OWN_DATASET set,
and drops the dataset again. The model is scripted; the MCP server and the database are real.
"""

import os
import uuid

import pytest

from fakes import FakeModel, tool_reply
from harness import running_app, wait_for_status

OWN = os.environ.get("OWN_DATASET")
pytestmark = pytest.mark.skipif(not OWN, reason="run through scripts/test-own-dataset.sh, which attaches the fixture")

RULE = {"type": "playlist", "listener": "mira", "window_days": 30,
        "min_minutes": 28, "max_minutes": 30, "unique_by": "artist"}
# What a model would work out from list_tables and describe_table: nothing here is in the app's code.
MAPPING = {"tracks_table": "song", "track_id": "song_id", "artist": "performer_id",
           "duration": "dur", "duration_unit": "s",
           "plays_table": "heard", "plays_track": "song_id", "played_at": "heard_on",
           "listener_column": "fan_id", "listener_value": "1",
           "listeners_table": "fans", "listener_id_column": "fan_id", "listener_handle_column": "nick"}
# One song per performer: 240+270+255+225+260+280+220 = 1750 s = 29.2 minutes.
PICKS = [{"id": str(i), "label": f"song {i}", "reason": "heard recently"} for i in (1, 3, 5, 7, 9, 11, 14)]


def script(mapping):
    return [tool_reply("list_tables", {"dataset": OWN}),
            tool_reply("describe_table", {"dataset": OWN, "table": "song"}),
            tool_reply("submit_answer", {"headline": "A 7-song playlist.", "kind": "recommendation",
                                         "selections": PICKS, "field_mapping": mapping})]


async def ask(client, mapping):
    r = await client.post("/api/runs", json={"question": "Make me a playlist", "dataset": OWN, "origin": "web",
                                             "rule": RULE}, headers={"Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    return await wait_for_status(client, r.json()["id"], timeout=20)


async def test_an_attached_dataset_is_listed_with_its_title(fresh_schema):
    async with running_app(FakeModel([]), schema=fresh_schema, tools="real") as (client, _):
        listed = {d["name"]: d for d in (await client.get("/api/datasets")).json()}
    assert listed[OWN]["title"] == "Own sample (test)" and listed[OWN]["status"] == "ready"


async def test_the_rule_check_passes_using_only_the_models_field_mapping(fresh_schema):
    async with running_app(FakeModel(script(MAPPING)), schema=fresh_schema, tools="real") as (client, _):
        run = await ask(client, MAPPING)
        listed = {d["name"]: d for d in (await client.get("/api/datasets")).json()}
    assert run["status"] == "succeeded", run.get("rule_check") or run.get("failure")
    assert run["rule_check"]["passed"] is True
    assert listed[OWN]["ambiguous_fields"] is not None  # the profile was built from the real schema


async def test_flags_cover_tables_once_not_their_views_or_monthly_pieces(fresh_schema):
    """D61: `dur` is flagged (abbreviation); the view song_list repeats it and isn't; the
    partitions of tips are hidden, so tips.amount is flagged once."""
    async with running_app(FakeModel(script(MAPPING)), schema=fresh_schema, tools="real") as (client, _):
        await ask(client, MAPPING)
        listed = {d["name"]: d for d in (await client.get("/api/datasets")).json()}
    flags = {f["field"]: f["kind"] for f in listed[OWN]["ambiguous_fields"]}
    assert flags == {"song.dur": "unit", "tips.amount": "unit"}


async def test_list_tables_marks_views_and_hides_partitions():
    from app.agent.tools import McpTools
    from app.config import load_settings
    async with McpTools.connect(load_settings().mcp_url) as tools:
        listed = {t["table"]: t for t in await tools.call("list_tables", {"dataset": OWN})}
    assert set(listed) == {"fans", "performer", "song", "heard", "song_list", "tips"}
    assert listed["song_list"]["kind"] == "view" and listed["tips"]["kind"] == "table"
    assert listed["tips"]["row_count"] == 2  # the parent holds every row


async def test_the_same_picks_fail_when_the_mapping_names_the_wrong_unit(fresh_schema):
    wrong = {**MAPPING, "duration_unit": "ms"}  # 1750 ms is under 2 seconds
    async with running_app(FakeModel(script(wrong)), schema=fresh_schema, tools="real") as (client, _):
        run = await ask(client, wrong)
    assert run["status"] == "succeeded_rule_failed" and run["rule_check"]["passed"] is False
