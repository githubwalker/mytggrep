import importlib

import pytest

import text_filter
from config import env_json_object


def test_env_json_object_empty_when_not_set(monkeypatch):
    monkeypatch.delenv("TEST_JSON", raising=False)
    assert env_json_object("TEST_JSON") == {}


def test_env_json_object_parses_nested_object(monkeypatch):
    monkeypatch.setenv("TEST_JSON", '{"thinking": {"type": "enabled", "budget_tokens": 1024}}')
    assert env_json_object("TEST_JSON") == {"thinking": {"type": "enabled", "budget_tokens": 1024}}


@pytest.mark.parametrize("raw", ['{"reasoning_effort": none}', '["reasoning_effort"]', '"none"'])
def test_env_json_object_rejects_invalid_or_non_object(monkeypatch, raw):
    monkeypatch.setenv("TEST_JSON", raw)
    with pytest.raises(SystemExit, match="TEST_JSON"):
        env_json_object("TEST_JSON")


@pytest.fixture
def reload_text_filter(monkeypatch):
    yield lambda: importlib.reload(text_filter)
    monkeypatch.undo()
    importlib.reload(text_filter)  # back to the settings from conftest


def test_obsolete_ai_thinking_stops_startup(monkeypatch, reload_text_filter):
    monkeypatch.setenv("AI_THINKING", "disabled")
    with pytest.raises(SystemExit, match="AI_EXTRA_PARAMS"):
        reload_text_filter()


def test_reserved_extra_param_stops_startup(monkeypatch, reload_text_filter):
    monkeypatch.delenv("AI_THINKING", raising=False)
    monkeypatch.setenv("AI_EXTRA_PARAMS", '{"model": "other"}')
    with pytest.raises(SystemExit, match="AI_EXTRA_PARAMS"):
        reload_text_filter()
