# ABOUTME: Basic tests for the -p/--prompt preparser in sgx
# ABOUTME: Covers dataclass, schema shape, and fallback behavior

import pytest

from sgx.search_preparser import SearchParameters, SEARCH_PARAMETERS_SCHEMA, parse_search_intent


def test_search_parameters_dataclass_defaults():
    p = SearchParameters(query="grok 4.3 reactions")
    assert p.query == "grok 4.3 reactions"
    assert p.count == 5
    assert p.after is None
    assert p.before is None
    assert p.web is False
    assert p.full is False


def test_search_parameters_schema_is_valid_json_schema():
    schema = SEARCH_PARAMETERS_SCHEMA
    assert schema["type"] == "object"
    assert "query" in schema["properties"]
    assert "required" in schema
    assert "query" in schema["required"]


def test_parse_search_intent_fallback_on_bad_output(monkeypatch):
    """If the LLM returns garbage, parse_search_intent should raise so CLI can fallback."""

    def fake_create_response(**kwargs):
        return {"output_text": "this is not json at all"}

    # Patch where it is actually imported inside the function
    monkeypatch.setattr("sgx.client.create_response", fake_create_response)

    with pytest.raises(RuntimeError, match="invalid JSON"):
        parse_search_intent("some random request")


def test_parse_search_intent_includes_todays_date(monkeypatch):
    """Relative dates ("last week") need an anchor: today's date in the prompt (#4)."""
    from datetime import date

    captured = {}

    def fake_create_response(**kwargs):
        captured.update(kwargs)
        return {"output_text": '{"query": "grok"}'}

    monkeypatch.setattr("sgx.client.create_response", fake_create_response)
    parse_search_intent("posts from last week about grok")
    system = captured["input"][0]["content"]
    assert date.today().isoformat() in system


def test_schema_drops_fields_the_cli_ignores():
    from sgx.search_preparser import SEARCH_PARAMETERS_SCHEMA

    props = SEARCH_PARAMETERS_SCHEMA["properties"]
    assert "allowed_x_handles" not in props
    assert "excluded_x_handles" not in props
    assert "enable_image_understanding" not in props
    assert "enable_video_understanding" not in props


def test_hallucinated_dates_are_dropped(monkeypatch):
    import sgx.client as client_mod

    monkeypatch.setattr(
        client_mod,
        "create_response",
        lambda **kw: {
            "output_text": '{"query": "q", "after": "last week", "before": "2026-11-30"}'
        },
    )

    params = parse_search_intent("anything")

    assert params.after is None  # invalid date discarded, not passed through
    assert params.before == "2026-11-30"


def test_out_of_range_count_is_clamped(monkeypatch):
    import sgx.client as client_mod

    monkeypatch.setattr(
        client_mod, "create_response", lambda **kw: {"output_text": '{"query": "q", "count": 99}'}
    )

    assert parse_search_intent("anything").count == 20
