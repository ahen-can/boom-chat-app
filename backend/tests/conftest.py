"""Shared test fixtures.

Database tests run inside Compose (`docker compose run --rm backend pytest`). Each test
gets its own throwaway schema in the `app` database, so tests never touch real history
and never see each other's rows. Without a database, those tests are skipped.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from app.db import apply_schema

APP_DSN = os.environ.get("APP_DSN")


@pytest.fixture
async def app_conn():
    """An autocommit connection whose search_path points at a fresh, migrated schema."""
    if not APP_DSN:
        pytest.skip("needs the Compose database (APP_DSN)")
    schema = f"test_{uuid.uuid4().hex[:12]}"
    conn = await psycopg.AsyncConnection.connect(APP_DSN, autocommit=True, row_factory=dict_row)
    try:
        await conn.execute(f'CREATE SCHEMA "{schema}"')
        await conn.execute(f'SET search_path TO "{schema}"')
        await apply_schema(conn)
        yield conn
    finally:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await conn.close()


@pytest.fixture
async def fresh_schema():
    """The name of a new, empty schema in the `app` database, dropped after the test.
    Pass it to harness.running_app() (twice, to simulate a restart over the same history)."""
    if not APP_DSN:
        pytest.skip("needs the Compose database (APP_DSN)")
    schema = f"test_{uuid.uuid4().hex[:12]}"
    async with await psycopg.AsyncConnection.connect(APP_DSN, autocommit=True) as conn:
        await conn.execute(f'CREATE SCHEMA "{schema}"')
    try:
        yield schema
    finally:
        async with await psycopg.AsyncConnection.connect(APP_DSN, autocommit=True) as conn:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
