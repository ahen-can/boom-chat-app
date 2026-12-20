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

Follow-up questions (D62). Without a conversation_id the run starts a new conversation
as its turn 1. With one, it becomes the next turn, under a lock on the conversation row,
so two follow-ups sent together are handled one after the other:

  1. A run with this key exists already  -> the retry rules above (never a 409).
  2. The last turn is unfinished          -> TurnInProgress (409). That includes a turn
     waiting for the user's clarification answer: the thread stays in order.
  3. Otherwise insert turn = last + 1, on the conversation's dataset.

This module only touches the database. Starting the run (the executor) is the caller's
job, after this transaction has committed, so the executor is sure to see the new row.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

MAX_KEY_LENGTH = 200  # matches the CHECK constraint in schema.sql

# A turn in one of these states blocks the next turn of its conversation.
UNFINISHED = ("queued", "running", "waiting_for_model", "needs_clarification")


class InvalidIdempotencyKey(ValueError):
    """Missing, empty or too long. The route answers 400."""


class IdempotencyKeyReused(Exception):
    """Same key, different request. The route answers 422 {"error": "idempotency_key_reused"}."""

    def __init__(self, run_id: Any):
        super().__init__(f"this Idempotency-Key was already used for a different request (run {run_id})")
        self.run_id = run_id


class ConversationNotFound(LookupError):
    """The route answers 404."""


class DatasetMismatch(ValueError):
    """A follow-up named another dataset than its conversation's. The route answers 422."""


class TurnInProgress(Exception):
    """The conversation's last turn is unfinished. The route answers 409."""

    def __init__(self, run_id: Any):
        super().__init__(f"the previous turn (run {run_id}) hasn't finished yet")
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
                     question: str, dataset: str | None, rule: dict[str, Any] | None, origin: str,
                     saved_question_id: int | None = None,
                     conversation_id: uuid.UUID | None = None) -> CreateResult:
    """Create the run for this key, or return the one an earlier copy created.

    `request` is the body exactly as the client sent it (used only for the hash). The
    other arguments are what the run stores: for a saved question, its current text,
    dataset and rule, snapshotted so later edits don't rewrite history. A follow-up
    (conversation_id given) may leave dataset as None: it takes the conversation's."""
    if not idempotency_key or not idempotency_key.strip() or len(idempotency_key) > MAX_KEY_LENGTH:
        raise InvalidIdempotencyKey(f"an Idempotency-Key header of 1 to {MAX_KEY_LENGTH} characters is required")
    fingerprint = request_hash(request)

    async def insert(conv_id: uuid.UUID, turn: int, run_dataset: str) -> dict[str, Any] | None:
        cur = await conn.execute(
            """
            INSERT INTO runs (idempotency_key, request_hash, origin, saved_question_id, question, dataset, rule,
                              conversation_id, turn)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING *
            """,
            (idempotency_key, fingerprint, origin, saved_question_id, question, run_dataset,
             Jsonb(rule) if rule is not None else None, conv_id, turn),
        )
        return await cur.fetchone()

    async def by_key() -> dict[str, Any] | None:
        cur = await conn.execute("SELECT * FROM runs WHERE idempotency_key = %s", (idempotency_key,))
        return await cur.fetchone()

    async with conn.transaction():
        if conversation_id is None:
            # A new conversation. The run goes in first; the conversation row only if the
            # run is new (the reference is checked at commit, see schema.sql).
            new_id = uuid.uuid4()
            created = await insert(new_id, 1, dataset)
            if created:
                await conn.execute("INSERT INTO conversations (id, dataset, title) VALUES (%s, %s, %s)",
                                   (new_id, dataset, question))
                return CreateResult(created, True)
        else:
            cur = await conn.execute("SELECT * FROM conversations WHERE id = %s FOR UPDATE", (conversation_id,))
            conversation = await cur.fetchone()
            if conversation is None:
                raise ConversationNotFound(f"no conversation with id {conversation_id}")
            if await by_key() is None:  # not a retry: the turn rules apply
                if dataset is not None and dataset != conversation["dataset"]:
                    raise DatasetMismatch(f"this conversation is about {conversation['dataset']!r}; "
                                          "start a new one for another dataset")
                cur = await conn.execute(
                    "SELECT id, status, turn FROM runs WHERE conversation_id = %s ORDER BY turn DESC LIMIT 1",
                    (conversation_id,))
                last = await cur.fetchone()
                if last and last["status"] in UNFINISHED:
                    raise TurnInProgress(last["id"])
                created = await insert(conversation_id, (last["turn"] if last else 0) + 1, conversation["dataset"])
                if created:
                    return CreateResult(created, True)

        existing = await by_key()

    if existing["request_hash"] != fingerprint:
        raise IdempotencyKeyReused(existing["id"])
    return CreateResult(existing, False)
