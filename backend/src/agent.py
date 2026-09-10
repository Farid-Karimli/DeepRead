import asyncio
import json
import os
import time
from uuid import uuid4

from pathlib import Path
from pprint import pprint
from io import BufferedIOBase, BytesIO
from src.types import ContentToCodeResult, PaperRecord
from claude_agent_sdk import ClaudeAgentOptions, query, ResultMessage

from src.agentic_localization.utils import resolve_model
from src.search import search_github, brave_find_github_repo, find_verified_github_repo
from src.utils import clone_repo_to_temp_dir, delete_temp_dir, normalize_github_repo_url, print_event
from src.agent_utils import (
    extract_github_urls_from_pdf,
    is_placeholder_github_url,
    extract_paper_info, 
    key_entities_schema, 
    single_content_map_schema,
    single_code_map_schema,
    normalize_identify_result,
    hydrate_code_snippet_filepaths,
    _merge_entities_into_matches,
    _normalize_snippet_dict,
    _parse_json_result, 
    EventCallback
)
from src.papermage_compat import hydrate_entity_contents, prepare_papermage_result_for_llm

from src.prompts import (
    build_identify_key_sections_prompt,
    build_single_content_to_code_mapping_prompt,
    build_code_to_content_mapping_prompt
)

from src.rerank import Reranker
from src.observability import (
    init_weave,
    op,
)

import logging
import warnings
logging.basicConfig(
    level=logging.ERROR,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
warnings.filterwarnings("ignore")

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

init_weave()


def _summarize_entities(entities: list[dict], max_items: int = 8) -> list[dict]:
    summary = [
        {
            "entity_id": entity.get("entity_id") or entity.get("section_id"),
            "content_type": entity.get("content_type"),
        }
        for entity in entities[:max_items]
        if isinstance(entity, dict)
    ]
    if len(entities) > max_items:
        summary.append({"remaining_entities": len(entities) - max_items})
    return summary
def _section_header_for_entity(entity: dict, papermage_result: dict | None) -> str:
    if not isinstance(papermage_result, dict):
        return ""
    content_type = entity.get("content_type") or "section"
    section_id = entity.get("section_id")
    if not isinstance(section_id, str) or not section_id:
        if content_type == "section":
            section_id = entity.get("entity_id")
        else:
            return ""
    for section in papermage_result.get("sections") or []:
        if isinstance(section, dict) and section.get("entity_id") == section_id:
            header = section.get("section_header")
            return header.strip() if isinstance(header, str) else ""
    return ""


def _localization_context_for_entity(
    entity: dict,
    *,
    paper_title: str = "",
    papermage_result: dict | None = None,
) -> str:
    lines: list[str] = []
    if paper_title.strip():
        lines.append(f"Paper title: {paper_title.strip()}")
    content_type = entity.get("content_type") or "section"
    if isinstance(content_type, str) and content_type:
        lines.append(f"Content type: {content_type}")
    header = _section_header_for_entity(entity, papermage_result)
    if header:
        lines.append(f"Section: {header}")
    return "\n".join(lines)


def _complete_code_snippets(raw_snippets) -> list[dict]:
    snippets: list[dict] = []
    if not isinstance(raw_snippets, list):
        return snippets
    required = ("content", "filepath", "start_line", "end_line")
    for snip in raw_snippets:
        if not isinstance(snip, dict):
            continue
        row = _normalize_snippet_dict(snip)
        if row is not None and all(key in row for key in required):
            snippets.append(row)
    return snippets


def _match_from_localization(entity: dict, localized: dict) -> dict:
    entity_id = entity.get("entity_id") or entity.get("section_id") or ""
    content_type = entity.get("content_type") or "section"
    content = entity.get("content") if isinstance(entity.get("content"), str) else ""
    match = {
        "entity_id": entity_id,
        "content_type": content_type,
        "content": content,
        "reasoning": localized.get("reasoning") or "",
        "verdict": localized.get("verdict") or "",
        "code_snippets": _complete_code_snippets(localized.get("code_snippets")),
    }
    section_id = entity.get("section_id")
    if isinstance(section_id, str) and section_id:
        match["section_id"] = section_id
    elif content_type == "section" and isinstance(entity_id, str) and entity_id:
        match["section_id"] = entity_id
    return match


class Agent:
    """
    Maps key sections of a research paper to code in the associated repository.

    Stage 1 (identify_key_sections) still uses Claude Code over PaperMage.
    Stage 2 maps each selected entity through the agentic localization
    planner (planner-only: file/symbol candidates resolved to whole-symbol
    spans, no crawl resolver).
    """
    def __init__(self, model: str = "sonnet", 
                 stream_events: bool = False,
                 temperature: float = 0.0):
        # Resolve aliases (sonnet/opus/haiku/opus5/...) to a full model id up
        # front, the same table `agentic_localization`'s planner/resolver use,
        # so `--model opus5` means the same thing everywhere and isn't left
        # to the Claude Code CLI's own (possibly different/stale) aliases.
        self.model = resolve_model(model)
        self.stream_events = stream_events
        self.temperature = temperature
        self.reranker = Reranker("cohere")
        self._claude_baseline = None
        self._plan_resolve_pipeline = None

    def _localization_pipeline(self):
        if self._plan_resolve_pipeline is None:
            from src.agentic_localization.pipeline import PlanResolvePipeline

            self._plan_resolve_pipeline = PlanResolvePipeline(
                model=self.model,
                stream_events=self.stream_events,
                temperature=self.temperature,
                kind="planner_only",
            )
        return self._plan_resolve_pipeline

    async def _test(self) -> None:
        prompt = "What is the capital of France?"
        options = ClaudeAgentOptions(
            allowed_tools=["Bash", "Glob"],
            cwd=".",
        )
        result = None
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, ResultMessage):
                result = message.result
        return result

    @op
    async def find_github_repo(self,
        paper_input: str | bytes,
    ) -> str:

        paper_info = extract_paper_info(paper_input)
        paper_info = extract_paper_info(paper_input)
        title = paper_info.get("title")
        authors = paper_info.get("authors")
        logger.info(f"Finding GitHub repository for paper: {title} by {authors}")
        return brave_find_github_repo(paper_title=title, paper_authors=authors, deep_search=True)

    @op
    async def identify_key_sections(
        self, 
        papermage_process_result: dict,
        on_event: EventCallback = None
    ):
        started_at = time.perf_counter()

        papermage_llm = prepare_papermage_result_for_llm(papermage_process_result)
        logger.info(
            "identify_key_sections: prepared candidate sections count=%d",
            len(papermage_llm.get("sections", [])),
        )

        papermage_result_path = f"./tmp/{uuid4()}.papermage.json"
        os.makedirs("./tmp", exist_ok=True)
        with open(papermage_result_path, "w") as f:
            json.dump(papermage_llm, f, ensure_ascii=False, indent=2)

        prompt = build_identify_key_sections_prompt(
            papermage_result_path=papermage_result_path,
        )

        agent_options = ClaudeAgentOptions(
            model=self.model,
            allowed_tools=["ReadFile", "Read", "Agent"],
            include_partial_messages=True,
            cwd=".",
            output_format={
                "type": "json_schema",
                "json_schema": key_entities_schema
                },
            )

        parsed_result = None
        async for message in query(prompt=prompt, options=agent_options):

            if isinstance(message, ResultMessage):
                parsed_result = _parse_json_result(message.result)
                if parsed_result is None:
                    cleaned = message.result.replace("```json", "").replace("```", "").strip()
                    logger.warning("identify_key_sections: failed to parse JSON result raw=%s", cleaned)
                    parsed_result = None

        parsed_result = normalize_identify_result(parsed_result)
        selected_entities = parsed_result.get("entities") if isinstance(parsed_result, dict) else None
        logger.info(
            "identify_key_sections: completed duration=%.2fs selected_entities_count=%s selected_entities_sample=%s",
            time.perf_counter() - started_at,
            len(selected_entities) if isinstance(selected_entities, list) else None,
            _summarize_entities(selected_entities) if isinstance(selected_entities, list) else None,
        )
        os.remove(papermage_result_path)
        return parsed_result

    @op
    async def map_key_sections_to_code(
        self,
        entities: list | dict,
        code_path: str = None,
        on_event: EventCallback = None,
        limit: int = None,
        repo_url: str | None = None,
        paper_title: str = "",
        papermage_result: dict | None = None,
    ) -> dict:
        started_at = time.perf_counter()
        if not repo_url:
            raise ValueError("repo_url must be provided for agentic localization.")

        if isinstance(entities, dict):
            entity_list = entities.get("entities")
            if not isinstance(entity_list, list):
                entity_list = entities.get("sections")
        else:
            entity_list = entities

        if not isinstance(entity_list, list):
            entity_list = []

        if limit is not None:
            entity_list = entity_list[:limit]
        entity_count = len(entity_list)
        if code_path is None:
            code_path = clone_repo_to_temp_dir(repo_url)
        logger.info(
            "map_key_sections_to_code: starting planner-only pipeline repo=%s path=%s entity_count=%s entities=%s",
            repo_url,
            code_path,
            entity_count,
            _summarize_entities(entity_list),
        )

        pipeline = self._localization_pipeline()
        matches: list[dict] = []
        for index, entity in enumerate(entity_list, start=1):
            if not isinstance(entity, dict):
                continue
            entity_id = entity.get("entity_id") or entity.get("section_id")
            content = entity.get("content") if isinstance(entity.get("content"), str) else ""
            logger.info(
                "map_key_sections_to_code: entity %d/%d id=%s type=%s",
                index,
                entity_count,
                entity_id,
                entity.get("content_type"),
            )
            if not content.strip():
                localized = {
                    "reasoning": "Entity has no text content to localize.",
                    "verdict": "not_applicable",
                    "code_snippets": [],
                }
            else:
                try:
                    localized = await pipeline.map_content_to_code(
                        content=content,
                        repo_url=repo_url,
                        context=_localization_context_for_entity(
                            entity,
                            paper_title=paper_title,
                            papermage_result=papermage_result,
                        ),
                    )
                except Exception as exc:
                    logger.exception(
                        "map_key_sections_to_code: localization failed entity_id=%s",
                        entity_id,
                    )
                    localized = {
                        "reasoning": f"Localization failed: {type(exc).__name__}: {exc}",
                        "verdict": "not_implemented",
                        "code_snippets": [],
                    }
            if not isinstance(localized, dict):
                localized = {
                    "reasoning": "Localization returned no structured result.",
                    "verdict": "not_implemented",
                    "code_snippets": [],
                }
            match = _match_from_localization(entity, localized)
            logger.info(
                "map_key_sections_to_code: entity %d/%d id=%s verdict=%s snippets=%d",
                index,
                entity_count,
                entity_id,
                match.get("verdict"),
                len(match.get("code_snippets") or []),
            )
            matches.append(match)

        parsed_result = {
            "matches": matches,
            "paper_title": paper_title,
        }
        parsed_result = hydrate_code_snippet_filepaths(parsed_result, code_path)
        logger.info(
            "map_key_sections_to_code: completed duration=%.2fs matching_results_count=%s",
            time.perf_counter() - started_at,
            len(matches),
        )
        return parsed_result


    @op
    async def map_content_to_code(
        self,
        content: str | bytes,
        repo_url: str,
        context: str,
        top_k: int = 5,
        memory_hints: list[dict] | None = None,
    ) -> ContentToCodeResult:
        """
            Maps a small piece of content to relevant code snippets. 
            Same as map_key_sections_to_code but on a smaller scale. 

            Args:
                content: A piece of text from the paper, or an image of content like formulas. 
                repo_path: Path to the repository of the code. 
                context: Optional context about the content - surrounding text, paper abstract, caption (for figures).
                top_k: Maximum number of reranked code snippets to return.
        """
        if self._claude_baseline is None:
            from src.baseline_agents.claude_baseline import ClaudeBaselineAgent
            self._claude_baseline = ClaudeBaselineAgent(
                model=self.model,
                stream_events=self.stream_events,
                temperature=self.temperature,
                reranker=self.reranker,
            )
        return await self._claude_baseline.map_content_to_code(
            content=content,
            repo_url=repo_url,
            context=context,
            top_k=top_k,
            memory_hints=memory_hints,
        )

    @op
    async def map_code_to_content(
        self, 
        code: str,
        paper_record: PaperRecord = None,
    ):
        papermage_result = paper_record.papermage_result
        if papermage_result is None:
            raise ValueError("paper_record has no papermage_result")

        papermage_llm = prepare_papermage_result_for_llm(papermage_result)

        os.makedirs("./tmp", exist_ok=True)
        path = f"./tmp/{paper_record.id}.papermage.json"

        with open(path, "w") as f:
            json.dump(papermage_llm, f, indent=4)

        try:
            prompt = build_code_to_content_mapping_prompt(
                code=code,
                papermage_result_path=path,
            )

            options = ClaudeAgentOptions(
                model=self.model,
                allowed_tools=["ReadFile", "Read"],
                include_partial_messages=True,
                cwd=".",
                output_format={
                    "type": "json_schema",
                    "json_schema": single_code_map_schema
                }
            )

            parsed_result = None
            async for message in query(prompt=prompt, options=options):
                if isinstance(message, ResultMessage):
                    parsed_result = _parse_json_result(message.result)
                    if parsed_result is None:
                        cleaned = message.result.replace("```json", "").replace("```", "").strip()
                        logger.warning("map_code_to_content: failed to parse JSON result raw=%s", cleaned)
                        parsed_result = None

            if isinstance(parsed_result, dict):
                from src.types import CodeToContentResult
                return CodeToContentResult.model_validate(parsed_result).model_dump()
            return parsed_result
        finally:
            if os.path.exists(path):
                os.remove(path)


    @op
    async def analyze_paper(
        self,
        file_input: bytes | str | Path | BufferedIOBase,
        papermage_process_result: dict = None,
        on_event: EventCallback = None,
        github_repo_url: str | None = None,
    ) -> dict:
        """
        Analyzes paper content for processing.
        """
        started_at = time.perf_counter()
        logger.info("analyze_paper: starting file_input_type=%s", type(file_input).__name__)
        if isinstance(file_input, (str, Path)):
            paper_raw = Path(file_input).read_bytes()
        elif isinstance(file_input, bytes):
            paper_raw = file_input
        elif isinstance(file_input, BufferedIOBase):
            file_input.seek(0)
            paper_raw = file_input.read()
            file_input.seek(0)
        else:
            raise TypeError(f"Unsupported file_input type: {type(file_input)}")
        if papermage_process_result is None:
            from src.process_pdf import papermage_process

            papermage_started_at = time.perf_counter()
            papermage_result = papermage_process(file_input)
            logger.info(
                "analyze_paper: papermage completed duration=%.2fs section_count=%d",
                time.perf_counter() - papermage_started_at,
                len(papermage_result.get("sections", [])) if isinstance(papermage_result, dict) else 0,
            )
        else:
            papermage_result = papermage_process_result

        key_sections_started_at = time.perf_counter()
        entities_result = await self.identify_key_sections(papermage_process_result=papermage_result)
        if entities_result is None:
            raise ValueError("No key sections found.")

        entities = entities_result.get("entities") if isinstance(entities_result, dict) else None
        if not isinstance(entities, list) or len(entities) == 0:
            raise ValueError("No key entities found.")
        
        logger.info("analyze_paper: key sections completed duration=%.2fs", time.perf_counter() - key_sections_started_at)
        logger.info("analyze_paper: selected key entities count=%d", len(entities))

        hydrate_entity_contents(entities, papermage_result)

        override_url = normalize_github_repo_url(github_repo_url) if github_repo_url else None
        if override_url:
            github_repo_url = override_url
            logger.info("analyze_paper: using override github URL=%s", github_repo_url)
        else:
            try:
                github_candidates = extract_github_urls_from_pdf(paper_raw)
            except ValueError:
                github_candidates = []

            github_repo_url = None
            for candidate_url in github_candidates:
                normalized_url = normalize_github_repo_url(candidate_url)
                if not normalized_url:
                    continue
                if is_placeholder_github_url(normalized_url):
                    logger.info(
                        "analyze_paper: skipping placeholder github URL=%s",
                        normalized_url,
                    )
                    continue
                github_repo_url = normalized_url
                logger.info("analyze_paper: using github URL=%s", github_repo_url)
                break

            if not github_repo_url:
                github_repo_url = find_verified_github_repo(paper_raw)
                logger.info("analyze_paper: using github URL (brave fallback)=%s", github_repo_url)

        if github_repo_url:
            entities_result["github_repo_url"] = github_repo_url
        else:
            raise ValueError("No GitHub repository URL found.")

        clone_started_at = time.perf_counter()
        repo_local_dir = clone_repo_to_temp_dir(github_repo_url)
        logger.info(
            "analyze_paper: repo ready duration=%.2fs path=%s",
            time.perf_counter() - clone_started_at,
            repo_local_dir,
        )

        code_mapping_started_at = time.perf_counter()
        paper_title = ""
        if isinstance(papermage_result, dict):
            raw_title = papermage_result.get("paper_title")
            if isinstance(raw_title, str):
                paper_title = raw_title.strip()

        code_result = await self.map_key_sections_to_code(
            entities=entities,
            code_path=repo_local_dir,
            repo_url=github_repo_url,
            paper_title=paper_title,
            papermage_result=papermage_result,
            on_event=on_event,
            limit=50,
        )
        if code_result is None:
            raise ValueError("No code result found.")

        # Stage-2 hydration: models often return absolute checkout paths; GitHub
        # API fetches require paths relative to the repository root.
        hydrate_code_snippet_filepaths(code_result, repo_local_dir)
        
        logger.info("analyze_paper: code mapping completed duration=%.2fs", time.perf_counter() - code_mapping_started_at)

        cleanup_started_at = time.perf_counter()
        delete_temp_dir(repo_local_dir)
        logger.info("analyze_paper: repo cleanup completed duration=%.2fs", time.perf_counter() - cleanup_started_at)

        merged = _merge_entities_into_matches(entities_result, code_result)
        paper_title = ""
        if isinstance(merged, dict):
            pt = merged.get("paper_title")
            if isinstance(pt, str) and pt.strip():
                paper_title = pt.strip()
        logger.info(
            "analyze_paper: completed duration=%.2fs paper_title=%s github_repo_url=%s",
            time.perf_counter() - started_at,
            paper_title or None,
            github_repo_url,
        )
        return {
            "paper_title": paper_title,
            "github_repo_url": entities_result.get("github_repo_url"),
            "code_result": merged,
        }


if __name__ == "__main__":
    agent = Agent()

    with open(f"./pretraining-papermage.json", 'r') as papermage_file:
        papermage_result = json.load(papermage_file)
        
    with open(f"./papers/pretraining-rl.pdf", 'rb') as paper_file:
        paper_raw = paper_file.read()

    final_result = asyncio.run(agent.analyze_paper(file_input=paper_raw, papermage_process_result=papermage_result))
        
    with open(f"./pretraining-rl.analyze_paper.final-result.json", 'w') as f:
        json.dump(final_result, f, indent=4)
