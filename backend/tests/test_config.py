"""Settings read from the environment: the run limits and the reasoning switch (D40, D49)."""

import pytest

from app.config import ConfigError, load_settings


def test_defaults(monkeypatch):
    monkeypatch.delenv("MAX_STEPS", raising=False)
    monkeypatch.delenv("RESEND_REASONING", raising=False)
    monkeypatch.delenv("MAX_TOOL_CALLS_PER_REPLY", raising=False)
    monkeypatch.delenv("MAX_TOKENS_PER_REPLY", raising=False)
    s = load_settings()
    assert s.max_tokens_per_reply == 8192
    assert s.max_steps == 16  # D57: the longest real run used 11
    assert s.max_tool_calls_per_reply == 8
    assert s.resend_reasoning is True


@pytest.mark.parametrize("raw, expected", [("on", True), ("true", True), ("1", True),
                                           ("off", False), ("FALSE", False), ("0", False), ("no", False)])
def test_resend_reasoning_values(monkeypatch, raw, expected):
    monkeypatch.setenv("RESEND_REASONING", raw)
    assert load_settings().resend_reasoning is expected


def test_a_typo_is_an_error_not_a_silent_default(monkeypatch):
    monkeypatch.setenv("RESEND_REASONING", "of")
    with pytest.raises(ConfigError, match="RESEND_REASONING"):
        load_settings()


def test_max_steps_from_the_environment(monkeypatch):
    monkeypatch.setenv("MAX_STEPS", "5")
    assert load_settings().max_steps == 5
    monkeypatch.setenv("MAX_STEPS", "0")
    with pytest.raises(ConfigError, match="MAX_STEPS"):
        load_settings()


def test_max_tokens_per_reply_from_the_environment(monkeypatch):
    monkeypatch.setenv("MAX_TOKENS_PER_REPLY", "16000")
    assert load_settings().max_tokens_per_reply == 16000
    # Reasoning shares this budget: 64 gave an empty reply in the Phase 2 check, 1024 worked.
    monkeypatch.setenv("MAX_TOKENS_PER_REPLY", "512")
    with pytest.raises(ConfigError, match="MAX_TOKENS_PER_REPLY"):
        load_settings()


def test_the_model_client_gets_the_setting(monkeypatch):
    from dataclasses import replace
    from app.main import make_model
    model = make_model(replace(load_settings(), sarvam_api_key="sk_test_x", max_tokens_per_reply=9000))
    assert model.max_tokens == 9000
