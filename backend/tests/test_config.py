"""Settings read from the environment: the step cap and the reasoning switch (D40)."""

import pytest

from app.config import ConfigError, load_settings


def test_defaults(monkeypatch):
    monkeypatch.delenv("MAX_STEPS", raising=False)
    monkeypatch.delenv("RESEND_REASONING", raising=False)
    monkeypatch.delenv("MAX_TOOL_CALLS_PER_REPLY", raising=False)
    s = load_settings()
    assert s.max_steps == 12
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
