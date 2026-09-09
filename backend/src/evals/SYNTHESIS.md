Eval synthesis (`manual_v1`)

54 annotations, 5 papers. All runs below are on the full set, one run each
(not averaged over repeats), produced by `evaluate.py` from each run's
predictions JSON.

## Full dataset (n=54)

| Config | Filepath top-1 | Hit@5 | Method acc. | IoU (correct fp) | s / ann. | Tool calls / ann. | Cost (54 ann.) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| v0.5 baseline (Claude Code harness, blind Search/ReadFile) | 61.1% (33/54) | 79.6% (43/54) | 71.4% (20/28) | 0.392 | 64.9s | 13.2 | **$19.73** (real) |
| v0.8 planner only (repo-map, no tools) | 75.9% (41/54) | 83.3% (45/54) | 61.8% (21/34) | 0.278 | 38.5s | 0 | **$1.52** (est.) |
| v0.8 planner + crawl (repo-map + guided resolver) | 61.1% (33/54) | 66.7% (36/54) | 63.0% (17/27) | 0.336 | 46.9s | 14.6 | **$10.98** (est.) |
| v0.8 planner only + memory (last 3 prior predictions/paper, no GT) | 72.2% (39/54) | 75.9% (41/54) | 69.7% (23/33) | 0.303 | 11.9s | 0 | **$2.69** (est.) |

Cost: v0.5 is the Claude Code SDK's own real billed `total_cost_usd`. The
planner-based configs call the Anthropic Messages API directly and never get
a real cost for free, so their figures are computed post-hoc by `evaluate.py`
(`estimate_cost_usd`) from logged token usage x published Anthropic pricing
for `claude-sonnet-4-5-20250929` ($3/$15 per MTok in/out, $6/MTok cache write
at the 1h TTL our callers request, $0.30/MTok cache read) — not billed
dollars, but should be close. Planner+crawl's cost includes both the
planner's and the resolver's own usage (`resolver_usage`, tracked separately
since the resolver can run a different model).

Memory (`--memory recent`, `src/evals/memory.py`): a naive in-memory store
per paper that feeds the last 3 prior *predictions* (never ground truth) for
the same paper into later calls as hints (predicted paths/verdict/reasoning
only). Only tested on planner-only so far.

`Mean input tokens` in the per-run `.md` files undercounts v0.5/baseline runs:
it only sums the raw `input_tokens` field, not `cache_read_input_tokens` /
`cache_creation_input_tokens`, which dominate Claude-Code-mediated calls. Use
the cost column above (real, from the SDK) for baseline spend, not tokens.

## Biggest signals

1. **Planner-only is the cheapest and fastest by a wide margin**: ~40% of
   baseline's latency (38.5s vs 64.9s/ann.), ~13x cheaper (~$1.52 vs ~$19.73
   for the full set), zero tool calls, while also having the *highest*
   filepath top-1 (75.9% vs baseline's 61.1%). This is the headline result:
   a plain repo-map + one LLM call beats blind Claude-Code tool-crawling on
   file localization, at a fraction of the cost.

2. **Crawl adds tool-use back (14.6 calls/ann.) and roughly matches baseline's
   file/localization accuracy** (61.1% filepath, tied with baseline; 0.336
   IoU vs baseline's 0.392) **at about half baseline's dollar cost** ($10.98
   vs $19.73). It does not clearly beat blind tool-crawling on accuracy in
   this run — planner-only remains the stronger accuracy result on this pass.

3. **Run-to-run variance is real.** A previous planner+crawl pass (not
   re-run here under identical instrumentation) showed materially higher
   filepath accuracy (~74%) than this run's 61.1%; the difference concentrates
   in one paper (`mistake_attribution`/MATT dropped from ~42% to ~17%
   filepath top-1 between passes). Treat single-run numbers as noisy,
   not exact effect sizes.

4. **Memory is a mixed bag on planner-only, not a clean win.** Adding the
   last 3 prior predictions per paper *drops* filepath top-1 (75.9% → 72.2%)
   and hit@5 (83.3% → 75.9%), but *raises* method accuracy (61.8% → 69.7%)
   and IoU (0.278 → 0.303) — consistent with memory nudging the model toward
   more specific spans (seeing "this paper's code lives in these kinds of
   places") at the cost of occasionally anchoring on the wrong file by
   analogy to a prior (different) claim. Cost also rises (~$1.52 → $2.69)
   since prior hints accumulate into the prompt over a paper's annotations.
   Given run-to-run variance (point 3), don't over-read a single pass, but
   this doesn't look like a slam-dunk case for memory on its own.

5. **Positioning for the paper**: since DeepRead's contribution is not
   agentic code localization, the simplest fair claim is planner-only vs.
   baseline — same task, dramatically cheaper and faster, no worse (in fact
   better on this metric) than blindly pointing Claude Code at the repo.
   Planner+crawl is a reasonable "if you want higher IoU/method-accuracy"
   option but its accuracy edge over baseline isn't consistent enough
   across runs to lean on for the headline claim.

## Methodology notes

- All three configs above are single full-54 runs with `process_metrics`
  instrumentation (tool calls, token usage, and — for v0.5 — real
  `total_cost_usd`) fully populated. Earlier v0.5/v0.8 full-54 runs used for
  prior analysis were missing this instrumentation and were superseded by
  the runs behind this table.
- Planner+crawl's resolver usage was previously silently dropped before
  being written to disk (`pipeline.py` only kept the planner's tokens); this
  is now fixed (`resolver_usage` + `resolve_model` persisted), and this
  synthesis's crawl numbers reflect the fix.

## Source artifacts

| Run | Predictions | Metrics |
| --- | --- | --- |
| v0.5 baseline | `v0.5/sonnet5-predictions.json` | `v0.5/sonnet5-metrics.md` |
| v0.8 planner only | `v0.8/planner-only-predictions.json` | `v0.8/planner-only-metrics.md` |
| v0.8 planner + crawl | `v0.8/planner-crawl-predictions.json` | `v0.8/planner-crawl-metrics.md` |
| v0.8 planner only + memory | `v0.8/planner-only-memory-predictions.json` | `v0.8/planner-only-memory-metrics.md` |

Other historical runs (v0.0, v0.1, v0.6 haiku, v0.7 planner, v0.8 menu,
v0.9 memory ablation on paper-1-only subsets) still exist under their
respective version folders but are not part of this comparison.
