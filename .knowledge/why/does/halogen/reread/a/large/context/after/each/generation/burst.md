---
status: green
revised_at: "2026-11-26T00:45:11+11:00"
---

Halogen can reread a large context for two distinct reasons: a retained-prefix guard counts new input against its replay allowance, or a near-tail prompt change makes a recurrent-state pin incompatible.

The deployed guard measures missing old tokens as max(0, held-cache), not len(ids)-cache. A full fresh read chunk plus one missing retained token previously exceeded the chunk allowance and discarded the entire lane. Numeric live evidence showed engine retained 40,937 of 40,938 followed by restored 0 for a 42,283-token prompt. tests/test_backend_halogen.py reproduces that one-token/full-new-chunk boundary and separately verifies that large missing retained prefixes still report Lost. The frontend was refreshed at an assisted idle boundary; direct native acceptance of this exact replay boundary remains to be measured.

The deployed replacement-tail mechanism preserves/replays bounded missing state up to scheduler.read_chunk_tokens and retains completed generation tails with replaceable pins. Retire an old pin only after the next request acquired its active region. The 262,144-position shared pool and 8,192-token prefill workspace retain 131,072-token per-request contexts. Interleaved 40k/36k synthetic contexts previously returned to retained tails with one pending token per 64 generated tokens, approximately 63, 74 and 92 tokens/s. This qualifies the burst-loop mechanism, not unlimited context capacity.

Near-tail edits remain a separate cause. halogen_control.py pins the end of each generation step; recurrent state cannot rewind. A slightly re-rendered assistant reply can invalidate that pin while an automatic prompt checkpoint lies tens of thousands of tokens earlier. Numeric live soak evidence includes held 52,426, next 52,811, common 52,299 followed by restored 0. Identical upper system/tool/startup fingerprints do not exclude this token-tail divergence.

The source now retains a replaceable prompt_handle on prefill independently of the generation-tail handle; replacing a tail leaves its prompt boundary pinned, and retiring an owner releases both. Deployment and native qualification of this second correction remain pending. Native qualification must determine whether overlapping pins duplicate KV occupancy and whether both survive keep_end. No production promise follows from scripted tests alone. The refreshed frontend also loads the speculation-counter forwarding change; availability still depends on the pinned native timing helper.

Retained caches are volatile RAM hints. Complete histories own correctness. Production probes use the gateway; direct native tests require an explicit controlled idle boundary and preservation of real work/holds. Never copy session prompts into diagnostics. Historical evidence is under ~/.local/state/halogen-trial/; current assisted soak numeric evidence is /tmp/agent-soak-20261126/.
