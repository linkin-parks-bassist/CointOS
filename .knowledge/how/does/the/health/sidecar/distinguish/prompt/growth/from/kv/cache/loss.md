---
status: green
revised_at: "2026-12-06T02:33:57+00:00"
---

`cointos.health_sidecar.check_kv_cache_misses` compares a local metric with the preceding local metric for the same instance, cache identity and backend. Existing cold-start, idle-expiry, engine-restart and prompt-shrink exclusions still apply. Its current-prompt gates require at least 16,384 prompt tokens, reuse below 50%, and at least 8,192 uncached tokens.

When the previous prompt size is positive, it also requires at least `min_uncached_tokens` missing previous-prefix tokens: `max(0, min(prompt_tokens, prev_prompt_tokens) - cached_tokens)`. New prompt growth alone therefore does not qualify as cache loss. A growing prompt with a genuine prior-prefix loss at the threshold still alerts. The existing thresholds and event payload remain unchanged.

For example, growth from 18,915 to 44,336 tokens with 18,908 reused has only seven missing prior-prefix tokens, despite 25,428 prefills. This is expected new-input work, not a large cache-loss event.

Proof:

```bash
.venv/bin/python -m unittest tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_distinguishes_prompt_growth_from_prefix_loss tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_detection_and_watermark tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_skips_expected_cold_starts_and_compaction tests.cointos.test_health_sidecar.HealthSidecarTests.test_kv_cache_miss_skips_first_turn_after_engine_restart_only
```
