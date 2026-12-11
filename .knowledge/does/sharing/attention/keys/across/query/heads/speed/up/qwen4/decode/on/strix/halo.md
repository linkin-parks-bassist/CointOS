---
status: green
revised_at: "2026-12-11T03:09:33+00:00"
---

Four query heads sharing a key/value head can load each 32-cell key tile together in contiguous 16-byte fragments. They reuse the tile in on-chip shared memory, with 129 half pairs per cell to distribute simultaneous reads across banks. Each wave preserves its own score order, softmax, value accumulator and cache addressing. Native commit `815229c` on `opti/qsa-share-key-tiles` enables this for single-token target attention with `QWEN_NATIVE_QSA_SHARED_KEYS=1` at padded KV extents of at least 4096. The default is off. Draft and batched verification have separate dispatch.

On a 4,343-token public review checkpoint, one lane with the draft off advanced from 43.22 to 48.00 fresh tokens/s, the medians of three alternating 64-token runs after warm-up. The four-head prototype matched all 7,946,240 FP32 logit words checked across 32 teacher-forced steps and all 64 greedy outputs.

The built serving bridge (`7aa17e04002f3a3e79d847ea8d99de797a37f85d79c76dd0f91ab18606235284`) ran a 3,944-token kernel review through an isolated CointOS scheduler, HTTP server and resident backend at context 262144. One lane generated a complete 100-token JSON answer in 32-token quanta. Both arms used the same binary, model, greedy settings and prompt with the draft off. Every answer matched byte for byte, including the four correct launch parameters. Across two cold-service runs per arm in off/on/on/off order, committed output tokens divided by scheduler decode seconds rose from 40.98 to 45.62 tok/s (+11.3%). These times exclude prompt ingestion.

The device fixture matched every output bit against the single-head kernel in 40 shape/mask cases, with masked-tile skipping both on and off, through 34,816 cells. A synthetic repeated attention call with 512 fixed, scattered four-cell groups measured 337→49 µs at 4,352 cells, 1045→143 µs at 16,896, and 952→207 µs at 34,816. Those timings cover only the attention operation.

Evidence under the cutover directory in [[what/is/the/current/qwen4/native/deployment.md]] is in `followon/verify-row-cost.kRAGWS/`. See `qsa-flow-review.log`, `qsa-four-head-fixture.log`, `qsa-four-head-operator.log`, and `target-qsa-flow/scheduler-{first-,}{off,on}.json`.
