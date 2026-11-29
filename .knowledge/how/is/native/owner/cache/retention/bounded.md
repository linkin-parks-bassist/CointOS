---
status: green
revised_at: "2026-11-26T12:30:16+11:00"
---

The Halogen frontend keeps volatile per-owner token metadata and prompt/tail pins in an LRU cache. Default max_owners is 64; HALOGEN_CONTROL_MAX_OWNERS sets a positive owner count. Optional HALOGEN_CONTROL_MAX_TOKENS bounds len(tokens)+len(prompt_tokens), independently of the engine's GB prompt-cache setting. engine.py passes these environment settings through without new process/session limits.

Select, prefill and think refresh recency under the native gate. Currently selected lane owners are protected; simultaneous active lanes or an active owner larger than the token budget can temporarily exceed the cache budget. Info/render reads do not create owners. An evicted owner's next selection is cold and ordinary exact-prefix/cache-loss recovery rebuilds it; native transcripts remain authoritative.

Eviction releases both prompt and generated-tail handles. A failed release keeps pin bookkeeping for retry and discards obsolete token arrays; later victims are still attempted. Subsequent operations retry pending cleanup. Optional eviction errors increment info.cache_cleanup_errors instead of converting already accepted generation into an inference failure. Explicit release_residents errors remain visible for the runtime's durable cleanup retry. Info also reports owner_cache_limit and owner_cache_token_limit. Outstanding failed releases can temporarily retain pin-only entries until the engine accepts cleanup.

Evidence: halogen_control.py and generated test_halogen_owner_cache.py cover LRU order, selected/in-flight owners, read-only queries, token budgets, namespace isolation, returning owners and partial release failure with an accepted decode. test_halogen_prompt_guard.py preserves KEEP/KEEPEND and prompt-tail reuse. The frontend was loaded at an idle engine boundary with persistent worker/session IDs preserved. Its info reports the default 64 limit. Two generated external code requests completed in 0.51/0.35 seconds; the warm call reused 44/64 input tokens, and its own cache was retired afterward. owner-cache-live.json retains this bounded check; thirteen-token outputs are not a general throughput benchmark.
