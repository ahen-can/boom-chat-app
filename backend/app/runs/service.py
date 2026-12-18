"""Creating a run, safely under retries (brief: "retries are safe").

The client picks an Idempotency-Key once per user action (a click, a CLI invocation) and
sends the same key on every retry of that action. Then:

  1. INSERT the run with that key. The key column is UNIQUE, and ON CONFLICT DO NOTHING
     means "if a run with this key exists, insert nothing and raise no error".
  2. If a row came back, this request created it: a new run (the route answers 202).
  3. If nothing came back, a run with this key already exists: read it.
       same request as the first time  -> return that run (the route answers 200)
       a different request             -> the client reused a key by mistake (422)

Why not "look first, insert if missing"? Two copies arriving together would both look,
both see nothing, and both insert. The UNIQUE constraint makes the database the referee:
if two inserts race, Postgres makes the second wait for the first to commit, then skips
it. Exactly one row, however close together the copies arrive.

"Same request" is judged by a hash of exactly what the client sent, so a retry is
recognised even if, say, a saved question's text was edited in between.

This module only touches the database. Starting the run (the executor) is the caller's
job, after this transaction has committed, so the executor is sure to see the new row.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

MAX_KEY_LENGTH = 200  # matches the CHECK constraint in schema.sql


class InvalidIdempotencyKey(ValueError):
    """Missing, empty or too long. The route answers 400."""


class IdempotencyKeyReused(Exception):
    """Same key, different request. The route answers 422 {"error": "idempotency_key_reused"}."""

    def __init__(self, run_id: Any):
        super().__init__(f"this Idempotency-Key was already used for a different request (run {run_id})")
        self.run_id = run_id


@dataclass
class CreateResult:
    run: dict[str, Any]
    created: bool  # True: this request made it (202). False: an earlier copy did (200).


def request_hash(request: dict[str, Any]) -> str:
    """A fingerprint of the request body. Key order and spacing don't change it."""
    canonical = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def create_run(conn: AsyncConnection, *, idempotency_key: str | None, request: dict[str, Any],
                     question: str, dataset: str, rule: dict[str, Any] | None, origin: str,
                     saved_question_id: int | None = None) -> CreateResult:
    """Create the run for this key, or return the one an earlier copy created.

    `request` is the body exactly as the client sent it (used only for the hash). The
    other arguments are what the run stores: for a saved question, its current text,
    dataset and rule, snapshotted so later edits don't rewrite history."""
    if not idempotency_key or not idempotency_key.strip() or len(idempotency_key) > MAX_KEY_LENGTH:
        raise InvalidIdempotencyKey(f"an Idempotency-Key header of 1 to {MAX_KEY_LENGTH} characters is required")
    fingerprint = request_hash(request)

    async with conn.transaction():
        cur = await conn.execute(
            """
            INSERT INTO runs (idempotency_key, request_hash, origin, saved_question_id, question, dataset, rule)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING *
            """,
            (idempotency_key, fingerprint, origin, saved_question_id, question, dataset,
             Jsonb(rule) if rule is not None else None),
        )
        created = await cur.fetchone()
        if created:
            return CreateResult(created, True)

        cur = await conn.execute("SELECT * FROM runs WHERE idempotency_key = %s", (idempotency_key,))
        existing = await cur.fetchone()

    if existing["request_hash"] != fingerprint:
        raise IdempotencyKeyReused(existing["id"])
    return CreateResult(existing, False)
