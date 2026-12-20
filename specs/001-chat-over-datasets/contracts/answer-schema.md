# Model-facing tool schemas (local tools; not on the MCP server)

These two tools are offered alongside the MCP tools. A run ends only through `submit_answer`, or pauses through `ask_user_clarification`.

## `submit_answer`
```json
{
  "headline": "string: the answer in one or two sentences, stated first",
  "kind": "recommendation | comparison | other",
  "table": {
    "columns": [{"label": "Total listening time", "unit": "min"}],
    "rows": [["..."]]
  },
  "selections": [
    {"id": "track id as returned by a tool", "label": "Artist – Title", "reason": "why it was picked",
     "values": {"duration_min": 4.1}}
  ],
  "field_mapping": {
    "tracks_table": "tracks", "track_id": "id", "artist": "artist_id",
    "duration": "length", "duration_unit": "ms",
    "plays_table": "plays", "plays_track": "track_id", "played_at": "played_at",
    "listener_column": "listener_id", "listener_value": "1",
    "listeners_table": "listeners", "listener_id_column": "id", "listener_handle_column": "handle"
  },
  "notes": "optional: caveats, e.g. no valid answer exists and why",
  "standalone_question": "optional: for a follow-up, the question rewritten to make sense on its own"
}
```
- `standalone_question` (D62) is asked for only on follow-up turns. It is optional, so a missing one never fails a run; when given it must be non-empty text. The page uses it to prefill Save.
- `table` is required when `kind` is `comparison`; every column has a label, and units where values are quantities.
- `selections` with reasons are required when `kind` is `recommendation`.
- `field_mapping` is required when the run has a rule. The rule check builds its verification query from it, with identifiers quoted and the query sent through the read-only path. No column name is hardcoded.
- `field_mapping` supplies names only. The listener, the window and the limits come from the run's rule, never from the answer (D38, D39). The rule check finds the listener itself: it looks up the rule's handle in `listeners_table.listener_handle_column` and reads `listener_id_column`. Zero or several matches fail the check.
- `listener_value` is optional. It is never used to read data. If it is given and differs from the id found by handle, the check reports a violation.
- `selections[].id` are the track ids the check fetches. A missing id, or one picked twice, is a violation.

## `ask_user_clarification`
```json
{ "field": "tracks.length", "question": "Is tracks.length in seconds or milliseconds?",
  "options": ["seconds", "milliseconds"], "why": "Needed to total the playlist duration." }
```
- `field` is required and must be `table.column` from the profile.
- The run moves to `needs_clarification`. A CLI-origin run ends there with exit code 3 and the message "Open the app and answer: <question>".
