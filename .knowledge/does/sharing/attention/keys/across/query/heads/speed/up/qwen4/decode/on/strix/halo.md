---
status: green
revised_at: "2026-12-11T03:31:40+00:00"
---

Four query heads sharing a key/value head cooperatively fetch each 32-cell key tile in contiguous 16-byte fragments and reuse it in on-chip shared memory. A 129-half-pair stride distributes simultaneous reads across banks. Each wave keeps its original score order, softmax, value accumulator and cache addressing. Native commit `815229c` on `opti/qsa-share-key-tiles` selects this single-token target kernel with `QWEN_NATIVE_QSA_SHARED_KEYS=1` at padded KV extents of at least 4096. The default is off.

**Raw decode.** On a 4,343-token checkpoint, the direct engine rose from 43.22 to 48.00 fresh tokens/s, the medians of three alternating 64-token runs after warm-up. All 7,946,240 FP32 logit words across 32 teacher-forced steps and all 64 greedy outputs matched.

An isolated CointOS scheduler, resident HTTP backend and bridge `7aa17e04002f3a3e79d847ea8d99de797a37f85d79c76dd0f91ab18606235284` ran the same public runbook task in both arms. Rates count committed output tokens per scheduler decode second and exclude prefill. Both used one lane, a 262144-token capacity, greedy decoding and 32-token quanta. At a 3,944-token prompt, two cold runs per arm in off/on/on/off order gave 40.98→45.62 tok/s (+11.3%) with identical complete 100-token answers. At 15,640 prompt tokens, one pair gave 38.02→45.02 (+18.4%). Both complete 117-token answers matched byte for byte and named the four correct launch parameters.

**Speculative decode.** The draft and batched target verifier use separate kernels. [[does/sharing/cache/tiles/speed/up/the/qwen4/batched/verifier/on/strix/halo.md]] owns the operator measurements and the separate scheduler trial for batched attention. On the 15,640-token task MTP gave 37.20→42.68 tok/s in the first pair and 43.81→36.92 in reverse order. The replay matched all 31 prefill frames, four decode budgets and all 117 generated IDs. The initial baseline produced different wording even from its own repeat. There is no established MTP speedup. A separate instrumented MTP run evaluated both scalar kernels on every eligible call using identical real cache and query inputs: all 163,840 output words across 40 calls matched. Its runtime is excluded.

The synthetic device fixture matched every output bit in 40 shape/mask cases with tile skipping both enabled and disabled, through 34,816 cells. Repeated attention calls with 512 fixed scattered four-cell groups took 337→49 µs at 4,352 cells, 1045→143 µs at 16,896 and 952→207 µs at 34,816.

Under the cutover directory in [[what/is/the/current/qwen4/native/deployment.md]], `followon/verify-row-cost.kRAGWS/` contains `qsa-flow-review.log`, `qsa-four-head-{fixture,operator}.log`, and `target-qsa-flow/` with scheduler receipts, comparable answers, public replay traces and `shadow/counts`.
