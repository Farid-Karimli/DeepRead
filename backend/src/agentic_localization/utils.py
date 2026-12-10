from typing import TypeVar

from pydantic import BaseModel

from src.agent_utils import _parse_json_result

MODEL_ALIASES = {
    "sonnet": "claude-sonnet-4-5-20250929",
    "opus": "claude-opus-4-1-20250805",
    "haiku": "claude-haiku-4-5-20251001",
    # Dateless model ids (Anthropic's Claude 4.6+ naming); "sonnet"/"opus" above
    # are kept pinned to the older dated snapshots so existing eval runs/aliases
    # don't change meaning under you. Use "sonnet5"/"opus5" to explicitly opt
    # into the current generation.
    "sonnet5": "claude-sonnet-5",
    "opus5": "claude-opus-5",
    # OpenAI (planner/resolver use the Responses API; baseline crawl uses Codex -
    # see `is_openai_model`, `openai_api.py`, `planner.py`, `resolver.py`, and
    # `src/baseline_agents/codex_baseline.py`).
    "gpt-sol": "gpt-5.6-sol",
    "gpt-terra": "gpt-5.6-terra",
}


def is_openai_model(model_id: str) -> bool:
    """True for OpenAI model ids (e.g. `gpt-5.6-sol`). Planner/resolver use
    the Responses API; baseline crawl uses the Codex SDK."""
    return (model_id or "").strip().lower().startswith("gpt-")

def resolve_model(model: str) -> str:
    key = (model or "").strip().lower()
    if key in MODEL_ALIASES:
        return MODEL_ALIASES[key]
    return model


# Newer/adaptive-effort models (Opus 5, Sonnet 5, ...) reject `temperature`
# outright - "`temperature` is deprecated for this model" (400) - rather than
# silently ignoring it, so callers must omit the kwarg entirely instead of
# passing 0.0. (GPT models are unaffected here; the Responses API path does
# not pass this Anthropic-specific kwarg.)
NO_TEMPERATURE_MODELS = frozenset({"claude-opus-5", "claude-sonnet-5", "claude-sonnet-5-5"})


def extract_anthropic_text(content: list) -> str:
    """Robustly pulls the final text block out of an Anthropic message's
    `content` list. Adaptive-thinking models (Opus 5, Sonnet 5, ...) can put
    one or more `thinking` blocks *before* the actual text block, so index
    `[0]` is no longer safe to assume is the answer - take the last block
    with a non-empty `.text` instead."""
    text = ""
    for block in content:
        block_text = getattr(block, "text", None)
        if block_text:
            text = block_text
    return text or ""


ModelT = TypeVar("ModelT", bound=BaseModel)


def parse_llm_output(raw_text: str, model: type[ModelT], what: str) -> ModelT:
    """Parse the model's JSON reply into `model`. Raises `ValueError` (which
    `ValidationError` subclasses) when the reply is not JSON or does not fit."""
    parsed = _parse_json_result(raw_text)
    if parsed is None:
        raise ValueError(f"{what}: model returned no parseable JSON: {raw_text[:500]!r}")
    return model.model_validate(parsed)


def supports_temperature(model_id: str) -> bool:
    return model_id not in NO_TEMPERATURE_MODELS


TERMINAL_PLANNER_VERDICTS = frozenset({"not_implemented", "not_applicable"})

RESOLVER_VERDICTS = frozenset({"implemented", "not_implemented", "not_applicable"})


def planner_verdict_skips_resolve(verdict: str | None) -> bool:
    """Planner outcomes that should not invoke the resolver (no line-level search)."""
    return (verdict or "").strip() in TERMINAL_PLANNER_VERDICTS


def finalize_resolver_verdict(
    *,
    snippets: list,
    model_verdict: str | None,
    model_reasoning: str | None,
) -> tuple[str, str]:
    """
    Resolver is authoritative: confirmed snippets imply implemented; none imply
    not_implemented unless the model explicitly chose not_applicable.
    """
    reasoning = (model_reasoning or "").strip()
    model_v = (model_verdict or "").strip()
    if model_v not in RESOLVER_VERDICTS:
        model_v = ""

    if len(snippets) == 0:
        if model_v == "not_applicable":
            return (
                "not_applicable",
                reasoning or "This content does not map to code in this repository.",
            )
        return (
            "not_implemented",
            reasoning
            or "No code in this repository implements the described content.",
        )

    if model_v == "not_applicable":
        return "not_applicable", reasoning
    return (
        "implemented",
        reasoning or "Located code that implements the described content.",
    )
