---
status: green
revised_at: "2026-11-26T00:39:48+11:00"
---

Halogen can reread a large context for two distinct reasons: a retained-prefix guard counts new input against its replay allowance, or a near-tail prompt change makes a recurrent-state pin incompatible.

The source guard measures missing old tokens as max(0, held-cache), not len(ids)-cache. A full fresh read chunk plus one missing retained token previously exceeded the chunk allowance and discarded the entire lane. Numeric live evidence showed engine retained40937of40938 followed by restored0for a42283-token prompt. tests/test_backend_halogen.py reproduces that one-token/full-new-chunk boundary and separately verifies that large missing retained prefixes still report Lost. Source correction and deployed native acceptance remain separate until the frontend is refreshed.

The deployed replacement-tail mechanism preserves/replays bounded missing state up to scheduler.read_chunk_tokens and retains completed generation tails with replaceable pins. Retire an old pin only after the next request acquired its active region. The262144-position shared pool and8192-token prefill workspace retain131072-token per-request contexts. Interleaved40k/36k synthetic contexts previously returned to retained tails with one pending token per64generated tokens, approximately63,74and92tokens/s. This qualifies the burst-loop mechanism, not unlimited context capacity.

Near-tail edits remain a separate cause. halogen_control.py pins the end of each generation step; recurrent state cannot rewind. A slightly re-rendered assistant reply can invalidate that pin while an automatic prompt checkpoint lies tens of thousands of tokens earlier. Numeric live soak evidence includes held52426,next52811,common52299 followed by restored0. Identical upper system/tool/startup fingerprints do not exclude this token-tail divergence.

Retaining a prompt-boundary pin alongside the tail is a proposed repair. Native qualification must determine whether overlapping pins duplicate KV occupancy and whether both survive keep_end. No production promise follows from scripted tests alone. Source-only speculation-counter forwarding likewise requires a frontend recreation before reliance.

Retained caches are volatile RAM hints. Complete histories own correctness. Production probes use the gateway; direct native tests require an explicit controlled idle boundary and preservation of real work/holds. Never copy session prompts into diagnostics. Historical evidence is under ~/.local/state/halogen-trial/; current assisted soak numeric evidence is /tmp/agent-soak-20261126/.
