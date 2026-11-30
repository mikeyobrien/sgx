# ABOUTME: Low-level client for xAI Responses API — specifically the privileged server-side x_search tool
# ABOUTME: Replicates the proven pattern from rho/extensions/x-search while staying small and testable

from __future__ import annotations

import json
import re
import time
from datetime import date
from typing import Any, Dict, List, Optional

import httpx

from . import __version__
from .auth import XaiAuthStore, get_xai_auth

# Single source of truth for the default model: cli, preparser, and the MCP
# server all import this so a bump can never leave one surface behind.
DEFAULT_MODEL = "grok-4.7"
MULTI_AGENT_MODEL = "grok-4.20-multi-agent"
USER_AGENT = f"sgx/{__version__} (+https://github.com/mikeyobrien/sgx)"

# Status codes that mean the access token is dead (expired or revoked).
_AUTH_FAILURE_STATUSES = (401, 403)

# Transient server/rate-limit statuses worth retrying with backoff.
_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
_MAX_ATTEMPTS = 3
_BACKOFF_BASE_SECONDS = 0.5
_BACKOFF_MAX_SECONDS = 8.0
# Response-body words that mean "your credentials are the problem", as opposed
# to a plan/tier/quota refusal that a token refresh cannot fix.
_AUTH_FAILURE_WORDS = ("token", "unauthorized", "unauthenticated", "expired", "invalid auth")
_NON_AUTH_403_WORDS = ("tier", "quota", "plan", "permission", "not entitled", "subscription")


class XaiApiError(RuntimeError):
    """A transport or HTTP failure talking to the xAI API.

    Subclasses RuntimeError so existing CLI/MCP error paths keep working, while
    carrying status_code/retryable so callers can tell an operational failure
    (exit 1) from an unexpected bug (exit 2).
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


def _refresh_sgx_token_now() -> bool:
    """Force-refresh the native sgx access token. True when it was refreshed."""
    try:
        return XaiAuthStore().refresh_sgx_access_token()
    except Exception:
        return False


def _active_source() -> Optional[str]:
    """Which credential source a store-resolved call will use ('sgx', 'hermes', ...)."""
    try:
        from .auth import resolve_credentials

        return str(resolve_credentials().get("source") or "")
    except Exception:
        return None


def _looks_like_auth_failure(status_code: int, body: str) -> bool:
    """True when a 401/403 is about credentials rather than plan/tier limits."""
    if status_code == 401:
        return True
    if status_code != 403:
        return False
    lowered = (body or "").lower()
    if any(word in lowered for word in _NON_AUTH_403_WORDS):
        return False
    return any(word in lowered for word in _AUTH_FAILURE_WORDS)


def _retry_after_seconds(resp: httpx.Response) -> Optional[float]:
    raw = resp.headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


def _backoff_seconds(attempt: int) -> float:
    return min(_BACKOFF_MAX_SECONDS, _BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))


def _send(
    method: str,
    path: str,
    *,
    json_body: Optional[dict],
    timeout: float,
    credentials: Optional[Dict[str, str]],
) -> httpx.Response:
    api_key, base_url = get_xai_auth(credentials)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "User-Agent": USER_AGENT,
    }
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        return client.request(
            method,
            f"{base_url.rstrip('/')}{path}",
            headers=headers,
            json=json_body,
        )


def _api_request(
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    timeout: float = 60.0,
    credentials: Optional[Dict[str, str]] = None,
    max_retries: int = _MAX_ATTEMPTS - 1,
) -> httpx.Response:
    """Send one xAI API request with bounded retries and a scoped auth refresh.

    - Transport failures (timeout, DNS, connection reset) raise XaiApiError
      after the retries are exhausted instead of leaking httpx exceptions.
    - 429/502/503/504 retry with exponential backoff (honouring Retry-After).
      POSTs only retry 429 — a 5xx may already have been processed and billed.
    - A 401 (or a credentials-flavoured 403) triggers one token refresh, but
      only when the active source is the native sgx store; an explicit
      credential override or an XAI_API_KEY/Hermes credential is never
      silently swapped for a rotated sgx token.
    """
    attempts = max(1, max_retries + 1)
    refresh_allowed = credentials is None and _active_source() == "sgx"
    refreshed = False

    for attempt in range(1, attempts + 1):
        try:
            resp = _send(
                method, path, json_body=json_body, timeout=timeout, credentials=credentials
            )
        except httpx.TimeoutException as exc:
            if attempt < attempts:
                time.sleep(_backoff_seconds(attempt))
                continue
            raise XaiApiError(
                f"xAI API request timed out after {timeout:.0f}s ({method} {path}). "
                "Retry, or raise the timeout for long research runs.",
                retryable=True,
            ) from exc
        except httpx.RequestError as exc:
            if attempt < attempts:
                time.sleep(_backoff_seconds(attempt))
                continue
            raise XaiApiError(
                f"Could not reach the xAI API ({method} {path}): {exc}. "
                "Check network connectivity and the base URL.",
                retryable=True,
            ) from exc

        if resp.status_code in _AUTH_FAILURE_STATUSES:
            if (
                refresh_allowed
                and not refreshed
                and _looks_like_auth_failure(resp.status_code, resp.text)
            ):
                refreshed = True
                if _refresh_sgx_token_now():
                    continue
            return resp

        retryable_status = resp.status_code in _RETRYABLE_STATUSES and (
            method.upper() == "GET" or resp.status_code == 429
        )
        if retryable_status and attempt < attempts:
            time.sleep(_retry_after_seconds(resp) or _backoff_seconds(attempt))
            continue
        return resp

    raise XaiApiError("xAI API request failed after retries", retryable=True)


def _raise_for_status(resp: httpx.Response, *, action: str) -> None:
    """Turn a non-2xx response into XaiApiError (retryable when transient)."""
    if resp.is_success:
        return
    try:
        body: Any = resp.json()
    except Exception:
        body = resp.text[:2000]
    raise XaiApiError(
        f"xAI API error {resp.status_code} during {action}: {body}",
        status_code=resp.status_code,
        retryable=resp.status_code in _RETRYABLE_STATUSES,
    )


_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _validate_date(value: Optional[str], flag: str) -> Optional[str]:
    """Reject anything that is not an ISO YYYY-MM-DD date, before spending a call."""
    if value is None:
        return None
    candidate = str(value).strip()
    if not candidate:
        return None
    # Strict YYYY-MM-DD: date.fromisoformat also accepts "20261101", which the
    # x_search tool does not.
    if not _ISO_DATE_RE.fullmatch(candidate):
        raise ValueError(f"{flag} must be an ISO date (YYYY-MM-DD), got {value!r}")
    try:
        return date.fromisoformat(candidate).isoformat()
    except ValueError as exc:
        raise ValueError(f"{flag} must be an ISO date (YYYY-MM-DD), got {value!r}") from exc


def _extract_output_text(data: dict) -> str:
    """Unified extraction of output_text from xAI Responses API shape.
    Handles both direct output_text and the output[] array form.
    """
    output_text = data.get("output_text") or ""
    if not output_text and isinstance(data.get("output"), list):
        for item in data["output"]:
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    output_text += part.get("text", "")
    return output_text.strip()


# Public name — cli/mcp/threads all need the same extraction; keep one impl.
extract_output_text = _extract_output_text


def slim_search_result(result: Dict[str, Any], *, include_raw: bool = False) -> Dict[str, Any]:
    """Drop the duplicative raw_text from a structured pure-X search result.

    In pure-X mode the model is schema-forced to emit exactly the JSON we
    parse into `results`, so raw_text is a byte-for-byte duplicate. In web
    mode (or when parsing produced no results) raw_text IS the answer and
    is always kept.
    """
    if include_raw or result.get("web") or not result.get("results"):
        return result
    return {k: v for k, v in result.items() if k != "raw_text"}


def probe_connectivity(
    *, timeout: float = 15.0, credentials: Optional[Dict[str, str]] = None
) -> Dict[str, Any]:
    """Cheap GET /models probe: burns no quota, proves the token is accepted."""
    try:
        resp = _api_request("GET", "/models", timeout=timeout, credentials=credentials)
    except Exception as exc:
        return {"checked": True, "ok": False, "status_code": None, "detail": str(exc)}
    if resp.status_code == 200:
        detail = "Token valid — xAI API reachable."
    elif resp.status_code in _AUTH_FAILURE_STATUSES:
        detail = "Token rejected by xAI (401/403). Run `sgx auth device-login` again."
    else:
        detail = f"API returned {resp.status_code} — token may still be fine."
    return {
        "checked": True,
        "ok": resp.status_code == 200,
        "status_code": resp.status_code,
        "detail": detail,
    }


def _get_x_search_schema(count: int) -> Dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["results"],
        "properties": {
            "results": {
                "type": "array",
                "maxItems": max(1, min(count, 20)),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["url", "text"],
                    "properties": {
                        "url": {"type": "string", "description": "Full X status URL"},
                        "text": {
                            "type": "string",
                            "description": "Post text (full when --full, otherwise may be truncated to ~500 chars)",
                        },
                        "author": {
                            "type": "string",
                            "description": "Author handle or display name",
                        },
                        "created_at": {
                            "type": "string",
                            "description": "ISO timestamp if available",
                        },
                    },
                },
            }
        },
    }


def x_search(
    query: str,
    *,
    count: int = 5,
    model: Optional[str] = None,
    web: bool = False,
    full: bool = False,
    after: Optional[str] = None,
    before: Optional[str] = None,
    credentials: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Perform a search using xAI's server-side tools via the Responses API.

    By default uses only the privileged `x_search` tool (X/Twitter).
    When `web=True`, also enables general `web_search` for hybrid results.

    Returns a dict with keys:
        results: list of {url, text, author?, created_at?} (when only X)
        raw_text: the model's raw output (for debugging)
        model: the model that was used
        query: original query
        web: whether web search was enabled
        full: whether full post text was requested
        after: optional start date (YYYY-MM-DD)
        before: optional end date (YYYY-MM-DD)
    """
    chosen_model = model or DEFAULT_MODEL

    # Date validation happens before any billed call: a malformed --after would
    # otherwise reach the API as-is and waste a request.
    after = _validate_date(after, "--after")
    before = _validate_date(before, "--before")
    if after and before and after > before:
        raise ValueError(f"--after ({after}) cannot be after --before ({before})")

    # Build x_search tool with optional date range filters
    x_search_tool: Dict[str, Any] = {"type": "x_search"}
    if after:
        x_search_tool["from_date"] = after
    if before:
        x_search_tool["to_date"] = before

    tools = [x_search_tool]
    if web:
        tools.append({"type": "web_search"})

    payload: Dict[str, Any] = {
        "model": chosen_model,
        "input": [
            {
                "role": "system",
                "content": (
                    "You are a search assistant. Use the built-in x_search tool (and web_search if available) "
                    "to find the most relevant and recent information. "
                    "Prefer high-quality primary sources and recent posts."
                ),
            },
            {
                "role": "user",
                "content": f"Research: {query}",
            },
        ],
        "tools": tools,
    }

    # Only force strict X-only JSON schema when doing pure X search
    if not web:
        payload["input"][0]["content"] = (
            "You are a search assistant. Use the built-in x_search tool to find real X posts. "
            "Return ONLY JSON that matches the provided JSON schema. Do not include markdown or extra keys."
        )
        text_rule = (
            "- Return the full original text of each post (no length limit).\n"
            if full
            else "- Keep post text to a reasonable length (up to ~500 characters). "
            "Truncate longer posts with '...' if needed.\n"
        )
        payload["input"][1]["content"] = (
            f"Find up to {max(1, min(count, 20))} recent and relevant X posts for the query: {json.dumps(query)}.\n\n"
            "Rules:\n"
            "- Only include direct X status URLs (https://x.com/<user>/status/<id>).\n"
            "- De-duplicate near-identical posts.\n"
            f"{text_rule}"
            "- If a field is unknown, omit it (do not fabricate)."
        )
        payload["text"] = {
            "format": {
                "type": "json_schema",
                "name": "x_search_results",
                "schema": _get_x_search_schema(count),
                "strict": True,
            }
        }

    resp = _api_request(
        "POST", "/responses", json_body=payload, timeout=60.0, credentials=credentials
    )

    if resp.status_code == 400 and "only the grok-4 family" in resp.text.lower():
        raise XaiApiError(
            f"xAI requires a Grok 4 family model for x_search. "
            f"Current model: {chosen_model}. Use --model {DEFAULT_MODEL} or another Grok 4 model.",
            status_code=400,
        )

    _raise_for_status(resp, action="x_search")

    data = resp.json()

    # Extract output text (Responses API shape)
    raw_text = _extract_output_text(data)

    # Try to parse the JSON the model was forced to emit
    results: List[Dict[str, Any]] = []
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
            results = parsed["results"]
    except Exception:
        # The model sometimes wraps in ```json fences even with strict mode
        import re

        m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", raw_text, re.I)
        if m:
            try:
                parsed = json.loads(m.group(1))
                results = parsed.get("results", []) if isinstance(parsed, dict) else []
            except Exception:
                pass

    citations = data.get("citations") or []
    if not isinstance(citations, list):
        citations = []

    return {
        "results": results,
        "citations": citations,
        "raw_text": raw_text,
        "model": chosen_model,
        "query": query,
        "web": web,
        # Tokens/billed-tool accounting: agents and operators need this to see
        # what a call cost without a separate billing surface.
        "usage": data.get("usage", {}) or {},
    }


# =============================================================================
# Multi-Agent Research (grok-4.20-multi-agent)
# =============================================================================

VALID_EFFORTS = {"low", "medium", "high", "xhigh"}

BUILTIN_TOOLS = {
    "web_search",
    "x_search",
    "code_execution",
    "collections_search",
}


def multi_agent_research(
    query: str,
    *,
    effort: str = "low",
    tools: Optional[List[str]] = None,
    credentials: Optional[Dict[str, str]] = None,
    timeout: float = 300.0,
) -> Dict[str, Any]:
    """
    Run a deep research query using xAI's multi-agent model.

    This spins up multiple specialized agents (controlled by `effort`) that
    collaborate and use server-side tools to produce a high-quality synthesized answer.

    Args:
        query: The research question.
        effort: One of "low", "medium", "high", "xhigh".
                low/medium ≈ 4 agents, high/xhigh ≈ 16 agents.
        tools: List of built-in tools to enable, e.g. ["web_search", "x_search"].
               Pass empty list or None to disable tools.
        credentials: Optional override for auth (mainly for testing).

    Returns:
        Dict containing:
            - output_text: The leader agent's final response
            - model: The model used
            - usage: Rich usage object from xAI (tokens + tool calls)
            - raw_response: The full API response (for advanced use / debugging)
            - query, effort, tools_used
    """
    if effort not in VALID_EFFORTS:
        raise ValueError(f"effort must be one of {VALID_EFFORTS}, got {effort!r}")

    # Build tools list
    enabled_tools: List[Dict[str, str]] = []
    if tools is None:
        # Sensible default for research
        enabled_tools = [{"type": "web_search"}, {"type": "x_search"}]
    else:
        for t in tools:
            if t in BUILTIN_TOOLS:
                enabled_tools.append({"type": t})
            else:
                raise ValueError(f"Unknown tool '{t}'. Supported: {sorted(BUILTIN_TOOLS)}")

    payload: Dict[str, Any] = {
        "model": MULTI_AGENT_MODEL,
        "input": [
            {
                "role": "user",
                "content": query,
            }
        ],
        "reasoning": {"effort": effort},
    }

    if enabled_tools:
        payload["tools"] = enabled_tools

    resp = _api_request(
        "POST", "/responses", json_body=payload, timeout=timeout, credentials=credentials
    )  # Multi-agent can take time

    _raise_for_status(resp, action="research")

    data = resp.json()

    # Extract the leader's final output text (multi-agent returns this differently than regular models)
    output_text = _extract_output_text(data)

    return {
        "output_text": output_text,
        "model": MULTI_AGENT_MODEL,
        "effort": effort,
        "tools_used": [t["type"] for t in enabled_tools],
        "usage": data.get("usage", {}),
        "raw_response": data,
        "query": query,
    }


def create_response(
    *,
    input: list,
    model: str,
    previous_response_id: Optional[str] = None,
    tools: Optional[list] = None,
    reasoning: Optional[dict] = None,
    text: Optional[dict] = None,
    credentials: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Low-level helper to create (or continue) a response using xAI's Responses API.

    Supports `previous_response_id` for stateful/persistent conversations (used by threads).

    Returns a dict with:
        - output_text
        - id (the new response ID)
        - usage
        - raw_response
        - model
    """
    payload: Dict[str, Any] = {
        "model": model,
        "input": input,
    }

    if previous_response_id:
        payload["previous_response_id"] = previous_response_id

    if tools:
        payload["tools"] = [{"type": t} if isinstance(t, str) else t for t in tools]

    if reasoning:
        payload["reasoning"] = reasoning

    if text:
        payload["text"] = text

    resp = _api_request(
        "POST", "/responses", json_body=payload, timeout=300.0, credentials=credentials
    )

    _raise_for_status(resp, action="create_response")

    data = resp.json()

    # Extract output text
    output_text = _extract_output_text(data)

    return {
        "id": data.get("id"),
        "output_text": output_text,
        "model": model,
        "usage": data.get("usage", {}),
        "raw_response": data,
    }


def retrieve_response(
    response_id: str,
    credentials: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Retrieve a previously stored response by its ID.
    Useful for reconstructing conversation history in threads.
    """
    resp = _api_request("GET", f"/responses/{response_id}", timeout=60.0, credentials=credentials)

    _raise_for_status(resp, action=f"retrieve_response({response_id})")

    return resp.json()
