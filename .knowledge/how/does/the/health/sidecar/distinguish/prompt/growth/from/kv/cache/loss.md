---
status: green
revised_at: "2026-12-06T10:10:07+00:00"
checked_at: '2026-12-14T01:34:29+00:00'
---

`cointos.health_sidecar.check_kv_cache_misses` compares a local metric with the preceding local metric for the same instance, cache identity and backend. Existing cold-start, idle-expiry, engine-restart and significant prompt-shrink exclusions still apply. Its current-prompt gates require at least 16,384 prompt tokens, reuse below 50%, and at least 8,192 uncached tokens.

When the previous prompt size is positive, it also requires at least `min_uncached_tokens` count-estimated missing previous-prefix tokens: `max(0, min(prompt_tokens, prev_prompt_tokens) - cached_tokens)`. New prompt growth alone therefore does not qualify. Growth from 18,915 to 44,336 tokens with 18,908 reused has only seven estimated missing tokens despite 25,428 prefills.

Every emitted miss includes `previous_metric_id`, `missing_prefix_tokens` and `prompt_shrink_tokens`. A positive shrink below the existing exclusion threshold is classified `prompt_shrink_prefix_change_possible`; otherwise classification is `cause_unknown`. These are content-free diagnostic hints, not proof of prefix equality, eviction or compaction. A 92,215-to-85,626-token transition with 24,576 reused still qualifies as a detected miss, exposing its 6,589-token shrink and paired metric IDs; the wake policy below separately checks its latency. Token-based cache-loss detection remains unchanged.

`HealthSidecar.check_kv_misses_now` owns the cache-miss wake policy. A detected miss produces an alert and diagnostic wake only when its finite numeric `first_output_seconds` exceeds 300 seconds. A value of exactly 300 seconds, a shorter delay or unavailable/invalid timing does not qualify. Raw metrics retain these observations, and the durable metrics watermark advances even when the entire batch is quiet. Mixed batches select the largest uncached-token count among qualifying slow misses only. Emitted summaries include seconds to first output. This measures observed first-output latency, which can include queue time; it does not isolate engine prefill duration. Other health incident types retain their existing policy.

Proof:

```bash
.venv/bin/python -m unittest tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_miss_wake_requires_more_than_300_seconds_to_first_output tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_miss_wake_selects_only_slow_misses_from_mixed_batch tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_classifies_small_shrink_without_suppressing_alert tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_distinguishes_prompt_growth_from_prefix_loss tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_detection_and_watermark tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_skips_expected_cold_starts_and_compaction tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_skips_first_turn_after_engine_restart_only
```
