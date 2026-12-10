import asyncio
import json
import logging
import time
from pathlib import Path

from anthropic import AsyncAnthropic

from src.agent_utils import resolver_schema
from src.config import ANTHROPIC_API_KEY
from src.observability import init_weave, log_summary, op
from src.prompts import build_resolver_crawl_prompt, build_resolver_menu_prompt
from src.types import CodeSnippet, ContentToCodeResult
from src.utils import clone_repo_to_temp_dir

from .schema import (
    CandidateSpan,
    PlannerCandidate,
    PlannerResult,
    RepoMap,
    ResolverOutput,
    ResolverSymbol,
)
from .repo_map import DEFAULT_CACHE_DIR, estimate_tokens, load_or_build
from .repo_map_tools import REPO_MAP_TOOL_SPECS, RepoMapToolRunner
from .utils import (
    extract_anthropic_text,
    finalize_resolver_verdict,
    is_openai_model,
    parse_llm_output,
    resolve_model,
    supports_temperature,
)
from .planner import Planner, _usage_dict

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

init_weave()

RESOLVER_SYSTEM_PROMPT = (
    "You localize content from scientific papers to the code that implements it. "
    "You work from a candidate set of symbols, not from the repository itself. "
    "You reply with a single JSON object matching the requested schema and nothing else."
)

RESOLVER_CRAWL_SYSTEM_PROMPT = (
    "You localize paper content to code. A Planner already proposed files and anchor symbols. "
    "Use the repo-map tools to confirm and narrow line ranges efficiently—start from those "
    "candidates before searching broadly. You will then return structured JSON with symbol "
    "span indices from lookup_symbol."
)

CRAWL_MAX_TOOL_TURNS = 12


CRAWL_FINAL_INSTRUCTION = (
    "Return your final localization as JSON only: reasoning, verdict "
    "(implemented | not_implemented | not_applicable), and symbols "
    "(filepath, name, span indices from lookup_symbol). "
    "Use not_implemented with empty symbols when investigation found no "
    "genuine implementation."
)


def _pack_resolver_result(
    output: ResolverOutput, snippets: list[CodeSnippet]
) -> ContentToCodeResult:
    verdict, reasoning = finalize_resolver_verdict(
        snippets=snippets,
        model_verdict=output.verdict,
        model_reasoning=output.reasoning,
    )
    return ContentToCodeResult(
        reasoning=reasoning, verdict=verdict, code_snippets=snippets
    )


def _read_span(path: Path, span: CandidateSpan) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return ""
    body = lines[span.start_line - 1 : span.end_line]
    return "\n".join(body)


def _add_usage(
    total: dict[str, int] | None, usage: dict[str, int] | None
) -> dict[str, int] | None:
    if not usage:
        return total
    if not total:
        return dict(usage)
    merged = dict(total)
    for key, val in usage.items():
        if val is None:
            continue
        merged[key] = (merged.get(key) or 0) + val
    return merged


class Resolver:
    def __init__(
        self,
        model: str = "sonnet",
        temperature: float = 0.0,
        cache_dir: str | Path = DEFAULT_CACHE_DIR,
        kind: str = "menu",  # menu | guided-crawl
    ) -> None:
        self.model = model
        self.temperature = temperature
        self.cache_dir = cache_dir
        self.kind = kind
        self._client = AsyncAnthropic(api_key=ANTHROPIC_API_KEY)
        self._last_metrics: dict | None = None

    @op(name="resolver_resolve_spans")
    def resolve_spans(
        self,
        symbols: list[ResolverSymbol],
        repo_map: RepoMap,
        repo_root: Path,
    ) -> list[CodeSnippet]:
        started_at = time.perf_counter()
        snippets: list[CodeSnippet] = []
        for symbol in symbols:
            record = repo_map.symbol(symbol.name, filepath=symbol.filepath)
            if record is None:
                continue
            menu = record.candidate_spans()
            for span_index in symbol.spans:
                # -1 is the whole symbol, which `candidate_spans` puts last.
                span = menu[span_index]
                snippets.append(
                    CodeSnippet(
                        content=_read_span(repo_root / symbol.filepath, span),
                        filepath=symbol.filepath,
                        start_line=span.start_line,
                        end_line=span.end_line,
                    )
                )
        duration_s = round(time.perf_counter() - started_at, 3)
        num_symbols = len(symbols)
        log_summary(
            "resolver_resolve_spans",
            {
                "duration_s": duration_s,
                "num_snippets": len(snippets),
                "num_symbols": num_symbols,
            },
        )
        logger.info(
            "resolve_spans: done duration=%.2fs snippets=%s symbols=%s",
            duration_s,
            len(snippets),
            num_symbols,
        )
        return snippets

    async def resolve(
        self,
        content: str,
        context: str,
        candidates: PlannerResult,
        repo_map: RepoMap,
        repo_root: Path,
    ) -> ContentToCodeResult:
        if self.kind == "menu":
            return await self._resolve_menu(
                content, context, candidates, repo_map, repo_root
            )
        if self.kind == "guided-crawl":
            return await self._resolve_guided_crawl(
                content, context, candidates, repo_map, repo_root
            )
        raise ValueError(f"unknown resolver kind: {self.kind}")

    @op(name="resolver_resolve_menu")
    async def _resolve_menu(
        self,
        content: str,
        context: str,
        candidates: PlannerResult,
        repo_map: RepoMap,
        repo_root: Path,
    ) -> ContentToCodeResult:
        # The menu goes into the prompt only; the planner's candidates stay as-is.
        menu_candidates = []
        for candidate in candidates.candidates:
            symbol_record = (
                repo_map.symbol(candidate.anchor_symbol, filepath=candidate.filepath)
                if candidate.anchor_symbol
                else None
            )
            spans = (
                [
                    {"index": i, **s.model_dump()}
                    for i, s in enumerate(symbol_record.candidate_spans())
                ]
                if symbol_record
                else []
            )
            menu_candidates.append({**candidate.model_dump(), "spans": spans})

        prompt = build_resolver_menu_prompt(
            content=content,
            context=context,
            candidates=menu_candidates,
            max_snippets=5,
        )

        model_id = resolve_model(self.model)
        logger.info(
            "resolve_menu: chars=%d est_tokens=~%d planner_candidates=%d model=%s",
            len(prompt),
            estimate_tokens(prompt),
            len(menu_candidates),
            model_id,
        )

        started_at = time.perf_counter()
        if is_openai_model(model_id):
            output, usage = await self._resolve_menu_openai(prompt, model_id)
            api = "openai"
        else:
            output, usage = await self._resolve_menu_anthropic(prompt, model_id)
            api = "anthropic"
        symbols = output.symbols

        llm_duration_s = round(time.perf_counter() - started_at, 3)
        menu_metrics = {
            "duration_s": llm_duration_s,
            "model": model_id,
            "api": api,
            "kind": "menu",
            "tool_calls": 0,
            "prompt_chars": len(prompt),
            "prompt_est_tokens": estimate_tokens(prompt),
            "usage": usage,
            "num_symbols": len(symbols),
            "planner_candidates": len(menu_candidates),
        }
        log_summary("resolver_resolve_menu", menu_metrics)
        self._last_metrics = menu_metrics
        logger.info(
            "resolve_menu: done duration=%.2fs symbols=%s in=%s out=%s",
            llm_duration_s,
            len(symbols),
            (usage or {}).get("input_tokens"),
            (usage or {}).get("output_tokens"),
        )

        snippets = self.resolve_spans(symbols, repo_map=repo_map, repo_root=repo_root)
        self._log_prediction_summary(snippets)
        return _pack_resolver_result(output, snippets)

    async def _resolve_menu_anthropic(
        self, prompt: str, model_id: str
    ) -> tuple[ResolverOutput, dict | None]:
        create_kwargs = {
            "model": model_id,
            "max_tokens": 4096,
            "system": RESOLVER_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {
                "format": {"type": "json_schema", "schema": resolver_schema},
            },
        }
        if supports_temperature(model_id):
            create_kwargs["temperature"] = self.temperature
        message = await self._client.messages.create(**create_kwargs)
        raw_text = extract_anthropic_text(message.content)
        output = parse_llm_output(raw_text, ResolverOutput, "resolve_menu")
        return output, _usage_dict(message.usage)

    async def _resolve_menu_openai(
        self, prompt: str, model_id: str
    ) -> tuple[ResolverOutput, dict | None]:
        from .openai_api import (
            PROMPT_CACHE_TTL,
            cached_developer_message,
            get_openai_client,
            json_schema_text,
            output_text,
            prompt_cache_key,
            usage_from_responses,
            user_message,
        )

        prefix = RESOLVER_SYSTEM_PROMPT
        response = await get_openai_client().responses.create(
            model=model_id,
            input=[cached_developer_message(prefix), user_message(prompt)],
            text=json_schema_text(
                name="resolver_result", schema=resolver_schema, strict=False
            ),
            prompt_cache_key=prompt_cache_key("menu", prefix),
            prompt_cache_options={"mode": "explicit", "ttl": PROMPT_CACHE_TTL},
            max_output_tokens=4096,
            store=False,
        )
        raw_text = output_text(response)
        output = parse_llm_output(raw_text, ResolverOutput, "resolve_menu")
        return output, usage_from_responses(response.usage)

    @op(name="resolver_resolve_crawl")
    async def _resolve_guided_crawl(
        self,
        content: str,
        context: str,
        candidates: PlannerResult,
        repo_map: RepoMap,
        repo_root: Path,
    ) -> ContentToCodeResult:
        model_id = resolve_model(self.model)
        planner_list = candidates.candidates
        if is_openai_model(model_id):
            return await self._resolve_guided_crawl_openai(
                content, context, candidates, repo_map, repo_root, model_id, planner_list
            )
        prefer_fps = [c.filepath for c in planner_list if c.filepath]
        prompt = build_resolver_crawl_prompt(
            content=content,
            context=context,
            planner_output=candidates.model_dump(),
            max_snippets=5,
        )
        runner = RepoMapToolRunner(
            repo_map, repo_root, prefer_filepaths=prefer_fps
        )

        logger.info(
            "resolve_crawl: chars=%d est_tokens=~%d planner_candidates=%d model=%s",
            len(prompt),
            estimate_tokens(prompt),
            len(planner_list),
            model_id,
        )

        started_at = time.perf_counter()
        messages: list[dict] = [{"role": "user", "content": prompt}]
        usage_total = None
        tool_calls = 0
        turns = 0
        use_temperature = supports_temperature(model_id)

        for _ in range(CRAWL_MAX_TOOL_TURNS):
            turns += 1
            turn_kwargs = {
                "model": model_id,
                "max_tokens": 4096,
                "cache_control": {"type": "ephemeral", "ttl": "1h"},
                "system": RESOLVER_CRAWL_SYSTEM_PROMPT,
                "messages": messages,
                "tools": REPO_MAP_TOOL_SPECS,
            }
            if use_temperature:
                turn_kwargs["temperature"] = self.temperature
            message = await self._client.messages.create(**turn_kwargs)
            usage_total = _add_usage(usage_total, _usage_dict(message.usage))
            messages.append({"role": "assistant", "content": message.content})
            tool_blocks = [
                b for b in message.content if getattr(b, "type", None) == "tool_use"
            ]
            if not tool_blocks:
                break
            tool_results = []
            for block in tool_blocks:
                tool_calls += 1
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": runner.dispatch(block.name, block.input),
                    }
                )
            messages.append({"role": "user", "content": tool_results})

        messages.append({"role": "user", "content": CRAWL_FINAL_INSTRUCTION})
        final_kwargs = {
            "model": model_id,
            "max_tokens": 4096,
            "system": RESOLVER_SYSTEM_PROMPT,
            "messages": messages,
            "output_config": {
                "format": {"type": "json_schema", "schema": resolver_schema},
            },
        }
        if use_temperature:
            final_kwargs["temperature"] = self.temperature
        final = await self._client.messages.create(**final_kwargs)
        usage_total = _add_usage(usage_total, _usage_dict(final.usage))

        raw_text = extract_anthropic_text(final.content)
        output = parse_llm_output(raw_text, ResolverOutput, "resolve_crawl")
        symbols = output.symbols

        duration_s = round(time.perf_counter() - started_at, 3)
        crawl_metrics = {
            "duration_s": duration_s,
            "model": model_id,
            "api": "anthropic",
            "kind": "guided-crawl",
            "prompt_chars": len(prompt),
            "prompt_est_tokens": estimate_tokens(prompt),
            "usage": usage_total,
            "num_symbols": len(symbols),
            "planner_candidates": len(planner_list),
            "tool_calls": tool_calls,
            "tool_turns": turns,
        }
        log_summary("resolver_resolve_crawl", crawl_metrics)
        self._last_metrics = crawl_metrics
        logger.info(
            "resolve_crawl: done duration=%.2fs symbols=%s tool_calls=%s in=%s out=%s",
            duration_s,
            len(symbols),
            tool_calls,
            (usage_total or {}).get("input_tokens"),
            (usage_total or {}).get("output_tokens"),
        )

        snippets = self.resolve_spans(symbols, repo_map=repo_map, repo_root=repo_root)
        self._log_prediction_summary(snippets)
        return _pack_resolver_result(output, snippets)

    async def _resolve_guided_crawl_openai(
        self,
        content: str,
        context: str,
        candidates: PlannerResult,
        repo_map: RepoMap,
        repo_root: Path,
        model_id: str,
        planner_list: list[PlannerCandidate],
    ) -> ContentToCodeResult:
        """Same repo-map tool loop as Claude crawl, via the OpenAI Responses API."""
        from .openai_api import (
            PROMPT_CACHE_TTL,
            cached_developer_message,
            function_calls,
            function_tools_from_anthropic,
            get_openai_client,
            json_schema_text,
            output_text,
            parse_tool_arguments,
            prompt_cache_key,
            usage_from_responses,
            user_message,
        )

        prefer_fps = [c.filepath for c in planner_list if c.filepath]
        prompt = build_resolver_crawl_prompt(
            content=content,
            context=context,
            planner_output=candidates.model_dump(),
            max_snippets=5,
        )
        runner = RepoMapToolRunner(
            repo_map, repo_root, prefer_filepaths=prefer_fps
        )
        logger.info(
            "resolve_crawl: chars=%d est_tokens=~%d planner_candidates=%d model=%s api=openai",
            len(prompt),
            estimate_tokens(prompt),
            len(planner_list),
            model_id,
        )

        client = get_openai_client()
        tools = function_tools_from_anthropic(REPO_MAP_TOOL_SPECS)
        cache_key = prompt_cache_key("crawl", RESOLVER_CRAWL_SYSTEM_PROMPT)
        input_items: list[dict] = [
            cached_developer_message(RESOLVER_CRAWL_SYSTEM_PROMPT),
            user_message(prompt),
        ]
        started_at = time.perf_counter()
        usage_total = None
        tool_calls = 0
        turns = 0

        for _ in range(CRAWL_MAX_TOOL_TURNS):
            turns += 1
            response = await client.responses.create(
                model=model_id,
                input=input_items,
                tools=tools,
                prompt_cache_key=cache_key,
                prompt_cache_options={"mode": "explicit", "ttl": PROMPT_CACHE_TTL},
                max_output_tokens=4096,
                store=False,
            )
            usage_total = _add_usage(usage_total, usage_from_responses(response.usage))
            input_items.extend(list(response.output or []))
            calls = function_calls(response)
            if not calls:
                break
            for call in calls:
                tool_calls += 1
                inp = parse_tool_arguments(getattr(call, "arguments", None))
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.call_id,
                        "output": runner.dispatch(call.name, inp),
                    }
                )

        input_items.append(user_message(CRAWL_FINAL_INSTRUCTION))
        final = await client.responses.create(
            model=model_id,
            input=input_items,
            text=json_schema_text(
                name="resolver_result", schema=resolver_schema, strict=False
            ),
            prompt_cache_key=cache_key,
            prompt_cache_options={"mode": "explicit", "ttl": PROMPT_CACHE_TTL},
            max_output_tokens=4096,
            store=False,
        )
        usage_total = _add_usage(usage_total, usage_from_responses(final.usage))

        raw_text = output_text(final)
        output = parse_llm_output(raw_text, ResolverOutput, "resolve_crawl")
        symbols = output.symbols

        duration_s = round(time.perf_counter() - started_at, 3)
        crawl_metrics = {
            "duration_s": duration_s,
            "model": model_id,
            "api": "openai",
            "kind": "guided-crawl",
            "prompt_chars": len(prompt),
            "prompt_est_tokens": estimate_tokens(prompt),
            "usage": usage_total,
            "num_symbols": len(symbols),
            "planner_candidates": len(planner_list),
            "tool_calls": tool_calls,
            "tool_turns": turns,
        }
        log_summary("resolver_resolve_crawl", crawl_metrics)
        self._last_metrics = crawl_metrics
        logger.info(
            "resolve_crawl: done api=openai duration=%.2fs symbols=%s tool_calls=%s in=%s out=%s",
            duration_s,
            len(symbols),
            tool_calls,
            (usage_total or {}).get("input_tokens"),
            (usage_total or {}).get("output_tokens"),
        )
        snippets = self.resolve_spans(symbols, repo_map=repo_map, repo_root=repo_root)
        self._log_prediction_summary(snippets)
        return _pack_resolver_result(output, snippets)

    def _log_prediction_summary(self, snippets: list[CodeSnippet]) -> None:
        log_summary(
            "prediction_summary",
            {
                "num_snippets": len(snippets),
                "top_filepath": snippets[0].filepath if snippets else None,
            },
        )
        logger.info("resolve: done snippets=%s", len(snippets))


if __name__ == "__main__":
    annotations_path = Path(__file__).parents[1] / "evals" / "annotations" / "manual_v1.json"
    paper = json.loads(annotations_path.read_text())["papers"][0]
    annotation = paper["annotations"][0]
    repo_path = paper["repo_path"].rstrip(". ")

    local_code_path = clone_repo_to_temp_dir(repo_path)
    repo_map = load_or_build(local_code_path, repo_url=repo_path, cache_dir=DEFAULT_CACHE_DIR)

    planner = Planner()
    candidates = asyncio.run(
        planner.get_candidates(
            repo_map=repo_map,
            content=annotation["claim_text"],
            context=f"Paper title: {paper.get('title', '')}\nSection: {annotation.get('section_ref', '')}",
        )
    )

    resolver = Resolver()
    print(asyncio.run(
        resolver.resolve(
            content=annotation["claim_text"],
            context=f"Paper title: {paper.get('title', '')}\nSection: {annotation.get('section_ref', '')}",
            candidates=candidates,
            repo_map=repo_map,
            repo_root=Path(local_code_path),
        )
    ))
