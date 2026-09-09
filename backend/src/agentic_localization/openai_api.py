"""OpenAI Responses API helpers for the planner and guided-crawl resolver.

GPT models use this the same way Claude uses `AsyncAnthropic.messages.create`:
one structured call (planner / menu) or a tool loop then a structured final
call (crawl). Prompt caching is explicit: a stable prefix with a breakpoint,
plus a per-paper `prompt_cache_key`.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from openai import AsyncOpenAI

from src.config import OPENAI_API_KEY

_client: AsyncOpenAI | None = None

PROMPT_CACHE_TTL = "30m"


def get_openai_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        if not OPENAI_API_KEY:
            raise RuntimeError(
                "OPENAI_API_KEY is not set; add it to backend/.env to run GPT models"
            )
        _client = AsyncOpenAI(api_key=OPENAI_API_KEY)
    return _client


def prompt_cache_key(kind: str, prefix: str) -> str:
    digest = hashlib.sha256(prefix.encode("utf-8")).hexdigest()[:24]
    return f"deepread-{kind}-{digest}"


def json_schema_text(*, name: str, schema: dict[str, Any], strict: bool) -> dict[str, Any]:
    return {
        "format": {
            "type": "json_schema",
            "name": name,
            "strict": strict,
            "schema": schema,
        }
    }


def function_tools_from_anthropic(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tools = []
    for spec in specs:
        tools.append(
            {
                "type": "function",
                "name": spec["name"],
                "description": spec.get("description") or "",
                "parameters": spec.get("input_schema") or {"type": "object", "properties": {}},
                "strict": False,
            }
        )
    return tools


def cached_developer_message(text: str) -> dict[str, Any]:
    return {
        "role": "developer",
        "content": [
            {
                "type": "input_text",
                "text": text,
                "prompt_cache_breakpoint": {"mode": "explicit"},
            }
        ],
    }


def user_message(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


def usage_from_responses(usage: Any) -> dict[str, Any] | None:
    """Normalize Responses `usage` into the Anthropic-shaped dict `evaluate.py` costs."""
    if usage is None:
        return None
    input_tokens = getattr(usage, "input_tokens", None) or 0
    output_tokens = getattr(usage, "output_tokens", None) or 0
    details = getattr(usage, "input_tokens_details", None)
    cached = 0
    cache_write = 0
    if details is not None:
        cached = getattr(details, "cached_tokens", None) or 0
        cache_write = getattr(details, "cache_write_tokens", None) or 0
    uncached = max(int(input_tokens) - int(cached), 0)
    return {
        "input_tokens": uncached,
        "output_tokens": int(output_tokens),
        "cache_read_input_tokens": int(cached),
        "cache_creation_input_tokens": int(cache_write),
    }


def output_text(response: Any) -> str:
    text = getattr(response, "output_text", None)
    if text:
        return text
    chunks: list[str] = []
    for item in getattr(response, "output", None) or []:
        for part in getattr(item, "content", None) or []:
            part_text = getattr(part, "text", None)
            if part_text:
                chunks.append(part_text)
    return "".join(chunks)


def function_calls(response: Any) -> list[Any]:
    return [
        item
        for item in (getattr(response, "output", None) or [])
        if getattr(item, "type", None) == "function_call"
    ]


def parse_tool_arguments(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
