"""Shared Codex SDK session for OpenAI-model baseline crawls.

The Codex Python SDK (`openai-codex`) talks to a local Codex app-server over
JSON-RPC. One session is started per eval agent and reused across annotations.
Planner and resolver GPT paths use the OpenAI Responses API instead.
"""

from __future__ import annotations

import logging
from typing import Any

from openai_codex import AsyncCodex, CodexConfig, Sandbox
from openai_codex.generated.v2_all import (
    CommandExecutionThreadItem,
    ListFilesCommandAction,
    ReadCommandAction,
    SearchCommandAction,
    ThreadTokenUsage,
)

from src.agent_utils import _parse_json_result
from src.config import OPENAI_API_KEY

logger = logging.getLogger(__name__)

CONTENT_TO_CODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "verdict": {"type": "string"},
        "code_snippets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "filepath": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["content", "filepath", "start_line", "end_line"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["reasoning", "verdict", "code_snippets"],
    "additionalProperties": False,
}


def usage_from_codex(token_usage: ThreadTokenUsage | None) -> dict[str, Any] | None:
    """Normalize Codex `ThreadTokenUsage` into the Anthropic-shaped dict that
    `evaluate.py` already knows how to cost (`input_tokens`, `output_tokens`,
    `cache_creation_input_tokens`, `cache_read_input_tokens`). Reasoning
    tokens are billed as output, so they are folded into `output_tokens`."""
    if token_usage is None:
        return None
    breakdown = token_usage.last
    return {
        "input_tokens": breakdown.input_tokens or 0,
        "output_tokens": (breakdown.output_tokens or 0)
        + (breakdown.reasoning_output_tokens or 0),
        "cache_creation_input_tokens": breakdown.cache_write_input_tokens or 0,
        "cache_read_input_tokens": breakdown.cached_input_tokens or 0,
        "reasoning_output_tokens": breakdown.reasoning_output_tokens or 0,
        "total_tokens": breakdown.total_tokens or 0,
    }


def process_metrics_from_codex_items(items: list[Any], duration_s: float) -> dict[str, Any]:
    """Best-effort process metrics from Codex thread items.

    Codex exposes tool use as `CommandExecutionThreadItem` (shell commands),
    not Claude-Code-style Search/ReadFile blocks. Prefer the SDK's parsed
    `command_actions` (search/read/listFiles) and fall back to matching the
    raw command string so `evaluate.py`'s tool-call rollup still works."""
    tool_names: list[str] = []
    search_steps: list[int] = []
    read_steps: list[int] = []
    files_read: list[str] = []
    search_patterns: list[str] = []
    events: list[dict[str, Any]] = []
    step = 0
    for item in items or []:
        root = getattr(item, "root", item)
        if not isinstance(root, CommandExecutionThreadItem):
            continue
        step += 1
        cmd = root.command or ""
        cmd_l = cmd.lower()
        tool_names.append("Bash")
        events.append(
            {
                "kind": "tool_use",
                "step": step,
                "tool": "Bash",
                "input": {"command": cmd},
            }
        )
        is_search = False
        is_read = False
        for action in root.command_actions or []:
            if isinstance(action, SearchCommandAction):
                is_search = True
                if action.query:
                    search_patterns.append(action.query)
            elif isinstance(action, ListFilesCommandAction):
                is_search = True
            elif isinstance(action, ReadCommandAction):
                is_read = True
                path = str(action.path) if action.path else ""
                if path and path not in files_read:
                    files_read.append(path)
        if not is_search:
            is_search = any(
                token in cmd_l
                for token in ("rg ", "grep ", "find ", "ls ", "fd ", "glob", "tree ")
            )
        if not is_read:
            is_read = any(
                token in cmd_l for token in ("cat ", "sed ", "head ", "tail ", "less ")
            )
        if is_search:
            search_steps.append(step)
        if is_read:
            read_steps.append(step)
    first_search = search_steps[0] if search_steps else None
    first_read = read_steps[0] if read_steps else None
    search_before_read = None
    if first_search is not None and first_read is not None:
        search_before_read = first_search < first_read
    elif first_search is not None:
        search_before_read = True
    elif first_read is not None:
        search_before_read = False
    return {
        "num_tool_calls": len(tool_names),
        "tool_sequence": tool_names,
        "num_searches": len(search_steps),
        "num_reads": len(read_steps),
        "num_unique_files_read": len(files_read),
        "files_read": files_read,
        "search_patterns": search_patterns[:20],
        "first_search_step": first_search,
        "first_read_step": first_read,
        "search_before_read": search_before_read,
        "duration_s": round(duration_s, 3),
        "num_errors": 0,
        "tool_trace_preview": events[:20],
    }


class CodexSession:
    """Long-lived AsyncCodex handle, authenticated with OPENAI_API_KEY."""

    def __init__(self) -> None:
        self._codex: AsyncCodex | None = None

    async def start(self) -> AsyncCodex:
        if self._codex is not None:
            return self._codex
        if not OPENAI_API_KEY:
            raise RuntimeError(
                "OPENAI_API_KEY is not set; add it to backend/.env to run GPT models"
            )
        env = {"OPENAI_API_KEY": OPENAI_API_KEY}
        self._codex = AsyncCodex(config=CodexConfig(env=env))
        await self._codex.__aenter__()
        try:
            await self._codex.login_api_key(OPENAI_API_KEY)
        except Exception as exc:
            logger.warning("codex login_api_key failed (may already be authed): %s", exc)
        return self._codex

    async def close(self) -> None:
        if self._codex is not None:
            await self._codex.__aexit__(None, None, None)
            self._codex = None

    async def run_json(
        self,
        prompt: str,
        *,
        model: str,
        cwd: str | None,
        output_schema: dict[str, Any],
        sandbox: Sandbox = Sandbox.read_only,
        base_instructions: str | None = None,
        ephemeral: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, list[Any]]:
        """Start a one-shot thread, run `prompt` with `output_schema`, return
        `(parsed_json, usage_dict, thread_items)`."""
        codex = await self.start()
        thread = await codex.thread_start(
            model=model,
            cwd=cwd,
            sandbox=sandbox,
            base_instructions=base_instructions,
            ephemeral=ephemeral,
        )
        result = await thread.run(prompt, output_schema=output_schema, sandbox=sandbox)
        if result.error is not None:
            logger.warning(
                "codex run_json: turn error %s",
                getattr(result.error, "message", result.error),
            )
        raw = result.final_response or ""
        parsed = _parse_json_result(raw)
        if parsed is None and raw:
            logger.warning("codex run_json: failed to parse JSON raw=%s", raw[:500])
        if not isinstance(parsed, dict):
            parsed = {}
        return parsed, usage_from_codex(result.usage), list(result.items or [])


_shared: CodexSession | None = None


def shared_session() -> CodexSession:
    """One Codex app-server per eval process (GPT baseline crawl)."""
    global _shared
    if _shared is None:
        _shared = CodexSession()
    return _shared


async def close_shared_session() -> None:
    global _shared
    if _shared is not None:
        await _shared.close()
        _shared = None
