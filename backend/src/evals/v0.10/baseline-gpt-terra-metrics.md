Results for `baseline-gpt-terra-metrics.json`.

## Overall

| Metric | Value |
| --- | --- |
| Total annotations | 54 |
| Errored | 0 |
| With prediction | 48 |
| Filepath accuracy (top-1) | 57.41% (31/54) |
| Filepath hit@5 | 75.93% (41/54) |
| Mean IoU (given correct filepath, top-1) | 0.404 (n=31) |
| Mean IoU (across all matching-filepath snippets) | 0.300 (n=41) |
| Class accuracy (given applicable) | 100.00% (16/16) |
| Method accuracy (given applicable) | 77.78% (21/27) |
| Mean duration (s) | 16.84 |
| Mean tool calls | 3.09 |
| Total cost (USD) | $4.5362 (estimated from token usage x published pricing) |
| Mean input tokens | 28289 |
| Mean output tokens | 1083 |

## By paper

| Paper | Annotations | Filepath accuracy | Filepath hit@5 | Mean IoU (correct filepath, top-1) | Mean IoU (matching filepaths) | Class accuracy (n applicable) | Method accuracy (n applicable) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| investigating_pre_training_objectives_for_generalization_in_vision_based_reinforcement_learning | 12 | 58.33% | 100.00% | 0.316 | 0.293 (n=12) | 100.00% (n=6) | 71.43% (n=7) |
| inference_time_intervention_eliciting_truthful_answers_from_a_language_mode | 12 | 50.00% | 66.67% | 0.354 | 0.179 (n=8) | N/A | 83.33% (n=6) |
| lora_low_rank_adaptation_of_large_lan_guage_models | 5 | 80.00% | 80.00% | 0.570 | 0.460 (n=4) | 100.00% (n=4) | 100.00% (n=4) |
| mistake_attribution_fine_grained_mistake_understanding_in_egocentric_videos | 12 | 58.33% | 58.33% | 0.409 | 0.422 (n=7) | 100.00% (n=3) | 75.00% (n=4) |
| v_jepa_2_self_supervised_video_models_enable_understanding_prediction_and_planning | 13 | 53.85% | 76.92% | 0.434 | 0.257 (n=10) | 100.00% (n=3) | 66.67% (n=6) |
