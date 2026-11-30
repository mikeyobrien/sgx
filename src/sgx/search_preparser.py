# ABOUTME: Preparser that turns natural language into structured SearchParameters for sgx search
# ABOUTME: Uses a lightweight LLM call with strict JSON schema to extract query, dates, count, web, full etc.

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Optional

from .client import DEFAULT_MODEL


@dataclass
class SearchParameters:
    """Structured parameters that the -p/--prompt mode extracts and feeds to x_search()."""

    query: str
    count: int = 5
    after: Optional[str] = None  # YYYY-MM-DD
    before: Optional[str] = None  # YYYY-MM-DD
    web: bool = False
    full: bool = False


# JSON Schema used for strict structured output from the preparser LLM.
# Only fields the CLI actually honours are declared: every extra property is
# tokens the model must emit and a field a caller can silently lose.
SEARCH_PARAMETERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["query"],
    "properties": {
        "query": {
            "type": "string",
            "description": "The core search topic or keywords the user wants to search for on X.",
        },
        "count": {
            "type": "integer",
            "minimum": 1,
            "maximum": 20,
            "description": "Desired number of X posts to return (1-20).",
        },
        "after": {
            "type": ["string", "null"],
            "description": "Start date in YYYY-MM-DD format. Only include posts after (or on) this date.",
        },
        "before": {
            "type": ["string", "null"],
            "description": "End date in YYYY-MM-DD format. Only include posts before (or on) this date.",
        },
        "web": {
            "type": "boolean",
            "description": "Whether the user also wants general web search results in addition to X.",
        },
        "full": {
            "type": "boolean",
            "description": "Whether the user wants the full original text of posts (instead of truncated).",
        },
    },
}


PREPARSER_SYSTEM_PROMPT = """You are an expert search intent parser for X (Twitter) and web search.

Your job is to read the user's natural language request and output a single, clean JSON object that matches the provided JSON schema exactly.

Rules:
- Always produce valid JSON. Do not add any extra text, markdown, or explanations.
- "query" should be a concise, effective search string (keywords, phrases, or topics).
- Normalize any date references ("last week", "yesterday", "March 2025", "past month") into strict YYYY-MM-DD for after/before when possible. If you cannot determine an exact date, leave after/before as null.
- Only set "web": true if the user explicitly asks for web results or general web information in addition to X posts.
- Only set "full": true if the user specifically wants the complete original post text.
- If the request is ambiguous, make the best reasonable guess for query and leave optional fields as null/false.
- Output MUST be a single JSON object matching the schema. Nothing else.
"""


def _clean_date(value: Any) -> Optional[str]:
    """Keep only real ISO dates; the preparser is an LLM and does hallucinate them."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def parse_search_intent(nl_prompt: str) -> SearchParameters:
    """
    Use a structured LLM call to turn a natural language search request into SearchParameters.
    """
    # Imported lazily: callers patch sgx.client.create_response to stub the call.
    from .client import create_response

    # Relative dates ("last week", "yesterday") can only be normalized
    # against a known today — without this the model has to guess.
    system_prompt = (
        PREPARSER_SYSTEM_PROMPT
        + f"\n- Today's date is {date.today().isoformat()}. Resolve all relative date references against it."
    )
    user_message = f"User request: {nl_prompt}\n\nReturn the JSON object now."

    result = create_response(
        input=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ],
        model=DEFAULT_MODEL,
        text={
            "format": {
                "type": "json_schema",
                "name": "search_parameters",
                "schema": SEARCH_PARAMETERS_SCHEMA,
                "strict": True,
            }
        },
    )

    output_text = result.get("output_text", "").strip()

    import json

    try:
        data = json.loads(output_text)
    except Exception as e:
        raise RuntimeError(f"Preparser returned invalid JSON: {output_text[:500]}") from e

    # Basic validation and construction
    if not isinstance(data, dict) or "query" not in data:
        raise RuntimeError(f"Preparser output missing required 'query' field: {data}")

    raw_count = data.get("count", 5)
    try:
        count = int(raw_count)
    except (TypeError, ValueError):
        count = 5

    return SearchParameters(
        query=str(data["query"]),
        count=max(1, min(count, 20)),
        after=_clean_date(data.get("after")),
        before=_clean_date(data.get("before")),
        web=bool(data.get("web", False)),
        full=bool(data.get("full", False)),
    )
