"""The backend starts, applies the schema, and reports its health without leaking the key.

Uses FastAPI's TestClient: a fake browser that calls the app directly, no network.
Needs the Compose database (APP_DSN). The MCP server may or may not be running.
"""

import os

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from fakes import FakeModel

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

FAKE_KEY = "sk_test_status_check_0123456789"


def make_client(key: str, monkeypatch) -> TestClient:
    monkeypatch.setenv("SARVAM_API_KEY", key)
    return TestClient(create_app(load_settings(), model=FakeModel()))


def test_status_reports_each_part(monkeypatch):
    with make_client(FAKE_KEY, monkeypatch) as client:
        r = client.get("/api/status")
    assert r.status_code == 200
    s = r.json()
    assert s["database"]["ok"] is True and s["database"]["saved_questions"] >= 1
    assert set(s["mcp"]) >= {"ok", "url"}
    # A fake model is reported as such, so the page never says "via Sarvam" for scripted answers.
    assert s["model"] == {"provider": "scripted", "id": load_settings().model_id, "api_key_configured": True}
    assert s["limits"]["max_model_calls"] == int(os.environ.get("MAX_MODEL_CALLS", "2"))
    settings = load_settings()
    assert s["limits"] == {"max_model_calls": settings.max_model_calls, "max_steps_per_run": settings.max_steps,
                           "max_tool_calls_per_reply": settings.max_tool_calls_per_reply,
                           "max_tokens_per_reply": settings.max_tokens_per_reply,
                           "resend_reasoning": settings.resend_reasoning}
    assert s["status"] in {"ok", "degraded"}
    assert FAKE_KEY not in r.text


def test_the_real_client_is_reported_as_sarvam(monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", FAKE_KEY)
    with TestClient(create_app(load_settings())) as client:  # the production model client; no call is made
        s = client.get("/api/status").json()
    assert s["model"]["provider"] == "sarvam"


def test_missing_key_is_reported_with_a_hint(monkeypatch):
    with make_client("", monkeypatch) as client:
        s = client.get("/api/status").json()
    assert s["status"] == "degraded"
    assert s["model"]["api_key_configured"] is False
    assert "SARVAM_API_KEY" in s["hint"]


def test_the_client_page_is_served(monkeypatch):
    with make_client(FAKE_KEY, monkeypatch) as client:
        r = client.get("/")
    assert r.status_code == 200 and "boom: chat over datasets" in r.text
