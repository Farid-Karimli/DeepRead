# Running Evaluations on Annotation Dataset

1. Activate the Python environment:
  ```{bash}
    cd backend
    source .venv/bin/activate
  ```
2. Run agent predictions:
  ```{bash}
    cd backend
    python -m src.evals.run                    # run all 54 annotations
    python -m src.evals.run --limit 5          # smoke test on first 5
    python -m src.evals.run --output out.json  # custom output path
    python -m src.evals.run --paper 2          # only run annotations for the 2nd paper (1-indexed)
    python -m src.evals.run --planner          # two-agent localization instead of the baseline agent
    python -m src.evals.run --paper 1 --pipeline planner_crawl --memory recent
  ```
  `--planner` swaps in `src.agentic_localization.planner.Planner`, which picks a file
  and anchor symbol from a serialized repo map with no tool calls. It emits the same
  prediction shape, so everything below applies to it unchanged.

  `--memory recent` processes annotations in their existing paper order. Each
  prediction (never ground truth) enters an in-memory per-paper store. The last
  three interactions are supplied to later calls from oldest to newest.
3. Evaluate agent performance:
  ```{bash}
    cd backend
    python -m src.evals.evaluate              # uses default predictions/output paths
    python -m src.evals.evaluate --predictions X.json --output Y.json
  ```

Computes, per annotation (using the agent's top-ranked predicted snippet):

- `filepath_correct`: does the predicted filepath match a ground-truth location?
- `filepath_hit_at_5`: does *any* of the (up to 5) predicted snippets' filepaths match
a ground-truth location, regardless of rank? Looser than `filepath_correct`, which
only looks at the top-ranked snippet; catches cases where the right file was found
but not ranked first (`filepath_hit_rank` records at what rank it was found).
- `correct_class` / `correct_method` (only when the filepath is correct): does the
predicted line range sit in the same class / method as the best-matching
ground-truth range? Marked `"not_applicable"` when the ground-truth range
isn't inside a class/method, or the file can't be parsed (Python files only).
This surfaces cases where the agent points at, e.g., a class/function
definition rather than the specific lines doing the described work.
- `best_iou` (only when the filepath is correct): max IoU between the top-ranked
predicted line range and the ground-truth locations in that file.
- `mean_iou_matching_filepaths`: average IoU across *all* (up to 5) predicted
snippets whose filepath matches a ground-truth location, not just the top-ranked
one. For each matching snippet, the max IoU against ground-truth locations
sharing its filepath is taken, then those per-snippet values are averaged.
`null` when no predicted snippet shares a filepath with a ground-truth location.

Since the class/method check reads real source files, it re-clones each
paper's repo on demand (cleaned up automatically when the script finishes).

Alongside the JSON output, a markdown summary (`.md`, same basename) is also written,
with an overall metrics table (including run-level duration / tool calls / tokens / cost,
rolled up from each prediction's `process_metrics`) and a by-paper breakdown table.

Cost prefers each record's real, SDK-reported `total_cost_usd` (from Claude-Code- or
Codex-mediated baseline calls). For records that only have `usage` token counts
(planner/resolver calls, which hit the Anthropic Messages API or OpenAI Responses
API directly and never get a real cost for free), cost is estimated
from token usage x published pricing (`ANTHROPIC_PRICING_USD_PER_MTOK` in
`evaluate.py`, which also covers GPT-5.6) and flagged as "(estimated ...)" in the markdown output. Covers both the
planner's own tokens (`usage`/`model`) and, for two-agent pipelines, the resolver's
separately-tracked tokens (`resolver_usage`/`resolve_model`, since the resolver can run a
different model than the planner).

## Models

`--model` accepts an alias (`sonnet`, `sonnet5`, `opus`, `opus5`, `gpt-sol`,
`gpt-terra`, `haiku`) or a full model id, resolved once via
`agentic_localization.utils.resolve_model` (used consistently by the baseline
dispatcher, `Planner`, and `Resolver`, so the same alias means the same model id
everywhere). Claude aliases go through the Anthropic API (planner/resolver)
or Claude Code SDK (baseline); `gpt-*` aliases go through the OpenAI Responses
API (planner/resolver) or Codex SDK (baseline — `src/baseline_agent.py` switches).
Add new aliases/pricing in `MODEL_ALIASES` (`agentic_localization/utils.py`)
and `ANTHROPIC_PRICING_USD_PER_MTOK` (`evaluate.py`).

Newer models can drop request params older ones accepted: Opus 5 rejects `temperature`
outright (`400: temperature is deprecated for this model`) instead of ignoring it, so
`planner.py`/`resolver.py` build their Anthropic API call kwargs conditionally via
`supports_temperature(model_id)` rather than always passing `temperature=0.0`. If a new
model breaks in a similar way, extend `NO_TEMPERATURE_MODELS` (or add an analogous
allow/deny set) in `agentic_localization/utils.py`.

## Observability (W&B Weave)

`run.py` initializes Weave (project `gardoslab/deepread` by default) and traces each
annotation as an `eval_run_annotation` op nesting `Agent.map_content_to_code`.
Each prediction record also stores:

- `tool_trace`: ordered Search / ReadFile calls (inputs + result previews)
- `process_metrics`: derived stats (`search_before_read`, files read, patterns, …)

Requires `WANDB_API_KEY` in the environment (already loaded from `backend/.env`).
Disable with `WEAVE_DISABLED=1`. Override project with `WEAVE_PROJECT=entity/project`.
