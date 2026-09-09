"""Codex SDK baseline: read-only sandbox crawl of the cloned repo."""

from __future__ import annotations

import logging
import time
from uuid import uuid4

from openai_codex import Sandbox

from src.agent_utils import hydrate_code_snippet_filepaths
from src.agentic_localization.utils import resolve_model
from src.codex_client import (
    CONTENT_TO_CODE_SCHEMA,
    close_shared_session,
    process_metrics_from_codex_items,
    shared_session,
)
from src.observability import log_summary, op
from src.prompts import build_single_content_to_code_mapping_prompt
from src.rerank import Reranker
from src.types import ContentToCodeResult
from src.utils import clone_repo_to_temp_dir

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

CODEX_BASELINE_INSTRUCTIONS = (
    "You localize content from scientific papers to the code that implements it. "
    "Inspect the repository at the working directory with read-only tools "
    "(search and read files). Reply with a single JSON object matching the "
    "requested schema and nothing else."
)


class CodexBaselineAgent:
    def __init__(
        self,
        model: str = "gpt-terra",
        stream_events: bool = False,
        temperature: float = 0.0,
        reranker: Reranker | None = None,
    ) -> None:
        self.model = resolve_model(model)
        self.stream_events = stream_events
        self.temperature = temperature
        self.reranker = reranker or Reranker("cohere")

    async def aclose(self) -> None:
        await close_shared_session()

    @op
    async def map_content_to_code(
        self,
        content: str | bytes,
        repo_url: str,
        context: str,
        top_k: int = 5,
        memory_hints: list[dict] | None = None,
    ) -> ContentToCodeResult:
        if isinstance(content, str):
            content_input = content
        else:
            with open(f"./temp/{uuid4()}.png") as image_file:
                image_file.write(content)
            content_input = image_file

        local_code_path = clone_repo_to_temp_dir(repo_url)
        prompt = build_single_content_to_code_mapping_prompt(
            content=content_input,
            repo_path=local_code_path,
            context=context,
            memory_hints=memory_hints,
        )
        logger.info(
            "map_content_to_code: prompt prepared chars=%d cwd=%s api=codex model=%s",
            len(prompt),
            repo_url,
            self.model,
        )

        started_at = time.perf_counter()
        parsed_result, usage, items = await shared_session().run_json(
            prompt,
            model=self.model,
            cwd=local_code_path,
            output_schema=CONTENT_TO_CODE_SCHEMA,
            sandbox=Sandbox.read_only,
            base_instructions=CODEX_BASELINE_INSTRUCTIONS,
        )
        duration_s = time.perf_counter() - started_at
        code_snippets = parsed_result.get("code_snippets")

        final = ContentToCodeResult(
            reasoning=parsed_result.get("reasoning") or "",
            verdict=parsed_result.get("verdict") or "",
            code_snippets=[],
        )

        process_metrics = process_metrics_from_codex_items(items, duration_s)
        process_metrics["usage"] = usage
        process_metrics["api"] = "codex"
        process_metrics["model"] = self.model
        logger.info(
            "map_content_to_code: completed duration=%.2fs mapped_count=%s process=%s",
            duration_s,
            len(code_snippets) if isinstance(code_snippets, list) else None,
            process_metrics,
        )

        if isinstance(code_snippets, list) and len(code_snippets) > 0:
            code_contents = [snippet.get("content") for snippet in code_snippets]
            reranking_query = f"{content}\n\n{context}" if context else f"{content}"
            reranked_results = self.reranker.rerank(
                query=reranking_query, documents=code_contents
            )
            logger.info(
                "map_content_to_code: reranked results count=%d",
                len(reranked_results),
            )
            ranked_indices = [
                result.get("index")
                for result in sorted(
                    reranked_results, key=lambda x: x.get("relevance_score"), reverse=True
                )
            ]
            final.code_snippets = [code_snippets[index] for index in ranked_indices[:top_k]]

        result = final.model_dump()
        hydrate_code_snippet_filepaths(result, local_code_path)
        result["tool_trace"] = process_metrics.pop("tool_trace_preview", [])
        result["process_metrics"] = process_metrics
        log_summary("process_metrics", process_metrics)
        log_summary(
            "prediction_summary",
            {
                "verdict": result.get("verdict"),
                "num_snippets": len(result.get("code_snippets") or []),
                "top_filepath": (
                    (result.get("code_snippets") or [{}])[0].get("filepath")
                    if result.get("code_snippets")
                    else None
                ),
            },
        )
        return result
