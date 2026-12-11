---
status: green
revised_at: "2026-12-11T01:01:35+00:00"
---

Production uses the bespoke native Qwen4 release `native-release-fast-enable` under `~/.local/state/cointos/qwen4-cutover-20261211T012151/`. Source is `1c70bc6ef05f03eca52caf051f978a6bf8a59631`; binary SHA-256 is `a0b9c245d35ac687c9533d998ba2e33d3409a9b969f9a57eda0109bbad66dd37`. The inference service was verified active with PID1278492. The deployment receipt is `fast-enablement-20261211/receipt.json`: deployed, context262144, chunked scheduling, MTP enabled, scheduler tool-result smoke passed. All four aliases share one native engine pool; all three Coins were resumed. The prior Vulkan executable and configuration remain rollback material, not the active deployment. VMM snapshots remain off.

The deployed source includes defaults-first optional settings, actual sampling penalties, retained resident caches, ported prefill operators, QSA packet-pool and ordered-score fixes, scalar/draft masked-tile skipping, MTP launcher enablement and resident draft inheritance. Loaded weights are reported explicitly so resident admission does not subtract their memory twice. Admin fast-path defaults are greedy with neutral penalties; they are not preferences requested by the Coins.

A real managed local agent completed a tool call through this deployment. Its approximately18–20k-token context decoded around33 tokens/s, with observed retained-cache reuse and prefill around265 tokens/s. This does not meet David's120+ tokens/s real-work goal. Do not call deployment or a successful tool roundtrip proof of that speed.

The earlier fast receipt was approximately114 tokens/s on a fixed ngram fixture with populated prefix64,31 timed output tokens and28/28 speculative proposals accepted, excluding startup and prefill (`qwen4-context-bench/native/CONTEXT.md`, native-v44 context pairs). It is not representative Coin throughput. The live engine is connected; the remaining issue is real-work performance, including speculative acceptance and long-context verification cost. Scalar masked-tile skipping does not optimize the separate batched verification attention path. No causal performance share has yet been established.

Retained finite-cache masked-tile device evidence covers40 synthetic cases and163840 output values; it does not establish arbitrary nonfinite or signed-zero bitwise equivalence. Previous long-prefill numerical gates and composed scheduler integration tests remain limited to their tested shapes. Preserve honest rates and working caches while diagnosing real performance; do not substitute a33 tokens/s demo for the requested120+ real task.
