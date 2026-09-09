Results for `planner-crawl-metrics.json`.

## Overall

| Metric | Value |
| --- | --- |
| Total annotations | 54 |
| Errored | 0 |
| With prediction | 37 |
| Filepath accuracy (top-1) | 61.11% (33/54) |
| Filepath hit@5 | 66.67% (36/54) |
| Mean IoU (given correct filepath, top-1) | 0.336 (n=33) |
| Mean IoU (across all matching-filepath snippets) | 0.289 (n=36) |
| Class accuracy (given applicable) | 100.00% (21/21) |
| Method accuracy (given applicable) | 62.96% (17/27) |
| Mean duration (s) | 46.89 |
| Mean tool calls | 14.56 |
| Total cost (USD) | $10.9828 (estimated from token usage x published pricing) |
| Mean input tokens | 11566 |
| Mean output tokens | 2661 |

## By paper

| Paper | Annotations | Filepath accuracy | Filepath hit@5 | Mean IoU (correct filepath, top-1) | Mean IoU (matching filepaths) | Class accuracy (n applicable) | Method accuracy (n applicable) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| investigating_pre_training_objectives_for_generalization_in_vision_based_reinforcement_learning | 12 | 100.00% | 100.00% | 0.173 | 0.211 (n=12) | 100.00% (n=9) | 40.00% (n=10) |
| inference_time_intervention_eliciting_truthful_answers_from_a_language_mode | 12 | 66.67% | 75.00% | 0.459 | 0.298 (n=9) | 100.00% (n=1) | 62.50% (n=8) |
| lora_low_rank_adaptation_of_large_lan_guage_models | 5 | 80.00% | 100.00% | 0.471 | 0.344 (n=5) | 100.00% (n=4) | 100.00% (n=4) |
| mistake_attribution_fine_grained_mistake_understanding_in_egocentric_videos | 12 | 16.67% | 16.67% | 0.676 | 0.682 (n=2) | 100.00% (n=1) | 100.00% (n=2) |
| v_jepa_2_self_supervised_video_models_enable_understanding_prediction_and_planning | 13 | 53.85% | 61.54% | 0.300 | 0.265 (n=8) | 100.00% (n=6) | 66.67% (n=3) |
