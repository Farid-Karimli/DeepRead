"""Eval entry point for the v0.5 baseline crawl.

Picks Claude Code (`src/baseline_agents/claude_baseline.py`) or Codex
(`src/baseline_agents/codex_baseline.py`) from the resolved model id.
Production `Agent` still exists for the rest of the app; evals use this
dispatcher so `--model gpt-sol` / `--model sonnet5` share one call site.
"""

from __future__ import annotations

from src.agentic_localization.utils import is_openai_model, resolve_model
from src.baseline_agents.claude_baseline import ClaudeBaselineAgent
from src.baseline_agents.codex_baseline import CodexBaselineAgent
from src.codex_client import close_shared_session
from src.rerank import Reranker
from src.types import ContentToCodeResult


class BaselineAgent:
    def __init__(
        self,
        model: str = "sonnet",
        stream_events: bool = False,
        temperature: float = 0.0,
    ) -> None:
        self.model = resolve_model(model)
        self.stream_events = stream_events
        self.temperature = temperature
        self.reranker = Reranker("cohere")
        if is_openai_model(self.model):
            self._impl = CodexBaselineAgent(
                model=self.model,
                stream_events=stream_events,
                temperature=temperature,
                reranker=self.reranker,
            )
        else:
            self._impl = ClaudeBaselineAgent(
                model=self.model,
                stream_events=stream_events,
                temperature=temperature,
                reranker=self.reranker,
            )

    async def map_content_to_code(
        self,
        content: str | bytes,
        repo_url: str,
        context: str,
        top_k: int = 5,
        memory_hints: list[dict] | None = None,
    ) -> ContentToCodeResult:
        return await self._impl.map_content_to_code(
            content=content,
            repo_url=repo_url,
            context=context,
            top_k=top_k,
            memory_hints=memory_hints,
        )

    async def aclose(self) -> None:
        closer = getattr(self._impl, "aclose", None)
        if closer is not None:
            await closer()
        else:
            await close_shared_session()
