---
status: green
revised_at: "2026-12-11T01:14:40+00:00"
---

The measured native speed gap is primarily inside speculative verification. On the same 4,343-token public CointOS source-review prompt, the exact live engine and kernel objects produced identical 96-token continuations directly and through NativeBackend. Both used 35 steps, 94 proposals, 61 accepted proposals and three ngram steps. Direct Engine measured 36.03 tokens/s; the bridge measured 38.36. Verification plus accepted-prefix replay consumed 86–88% of elapsed time. These single-arm observations do not establish a general rate.

The current engine reproduces the earlier fast path: the unchanged historical fixture, linked to current live engine/kernel objects, produced 119.91 tokens/s with the same seed and identical proposals, acceptance and emissions as native-v44. The corroborated archived 64-token prefix produces two 15-row verification packets with 14 accepted proposals each, then one scalar step. Ordinary neural drafting in `Engine::step_mtp` is capped at two proposals, producing three-row packets. The source-review arm therefore spends more verification time per committed token. The wrapper did not lose the 15-row kernel. Allocated capacity was 262144 in both comparisons.

One integration configuration mismatch adds avoidable recomputation: live settings omit `QWEN_NATIVE_VERIFY_SNAPSHOTS`. For two/three-row verification this option preserves intermediate recurrent/PLE state. Without it, partial acceptance restores the old boundary and recomputes the accepted prefix at a different batch width. Baseline replay consumed 494.8 ms of 2.503 s. Snapshot-only replay consumed 110.6 ms, with remaining replay on larger ngram packets; throughput measured 43.21 tokens/s. Snapshot-only continuation first differs at output index 72, so this is neither an identical-output speed comparison nor an independent continuation oracle. Nothing was deployed from this test.

Live settings also omit `QWEN_NATIVE_QSA_CHUNK_STAGE`; speculative verification does not inherit committed-prefill staging. Staging-only preserves all 96 IDs but showed no demonstrated speed gain. Enabling this flag is not an established solution.

Receipts live in `~/.local/state/cointos/qwen4-cutover-20261211T012151/followon/integration-settings-ab/`. Accounting bridge `4c3f3a6` and direct fixture `8c69e8d` use unchanged live engine/kernel objects. Independent review confirms phase totals and ID parity. Diagnostics ran while production was idle, without pausing Coins or changing production configuration.

Context audit `f2a38d3` excludes scanning the entire allocated capacity, resident prompt duplication and a four-lane partition defect. Four aliases share one engine lane. Populated attention depth and competing prefill remain separate scaling factors; their causal shares were not measured here. [[what/is/the/current/qwen4/native/deployment.md]] owns active deployment. The remaining work is correct retained state and useful larger speculative packets on real tasks.
