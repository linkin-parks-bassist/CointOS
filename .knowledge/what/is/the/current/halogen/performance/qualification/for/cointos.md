---
status: green
revised_at: "2026-11-25T23:07:50+11:00"
---

Ordinary performance restoration remains unqualified. David's expected decode floor is about 84 tokens/s, typical about 90 and favorable code peaks about 120. These are user acceptance expectations, not measurements established by the current short fixtures. Bounded real-hardware probes through the normal scheduler are authorized for this investigation; preserve live work, user holds, factory-disabled state, memory admission and cache configuration.

Matched public code probes used 96 prompt tokens, temperature 0, 512 output tokens, identical output hashes and no overlapping thought. Cold versus immediate-warm results:

| Condition | Wall output tok/s | Approx. post-first-output tok/s | TTFT seconds | Reported completed native chunk tok/s |
| --- | ---: | ---: | ---: | --- |
| Cold GPU | 79.63 | 83.15 | .272 | 70.0, 96.7, 94.9 |
| Immediate warm GPU | 78.50 | 79.94 | .117 | 70.4, 99.3, 94.5 |

Initial GPU frequency was 754 versus 2283 MHz, yet first-chunk speed remained about 70. Clock ramp alone does not explain that first chunk. The separate sampled temperature-.7 illustration ended at 469 tokens and 69.89 wall tok/s; its different trajectory/output length is not a matched comparison or an assertion about ordinary sampling defaults.

The controlled 128-versus-512 scheduler-chunk pair also matched prompt/output/hash with no overlap: 128 produced 80.19 wall and 84.22 approximate post-first-output tok/s; 512 produced 79.70 and 83.79. The roughly .6% difference provides no meaningful benefit from raising the chunk and does not establish GEN/KEEP boundary overhead as the cause. The larger chunk's final native rate was not observed before thought retirement, so only its wall comparison is qualified. Original chunk_tokens:128 and slice_seconds:5 were restored with readback; all probes stopped.

The ledger rate is the last completed native chunk, rounded to one decimal: backend_halogen.py derives tokens/generation_seconds; halogen_control.py obtains that duration from native decode_ms; lanes.py publishes it. It is not whole-request throughput or an aggregate native decode counter. Aggregate counters remain absent in these artifacts; post-first-output rates still include scheduling/transport and are approximate.

Evidence: /tmp/cointel-cold-warm-comparison.json, /tmp/cointel-paired-{cold_greedy,immediate_warm_greedy,immediate_warm_sampled_0_7}.json and /tmp/cointel-chunk-comparison.json. The original /tmp/cointel-code-hardware-512.json showed 76.43 wall tok/s, .298-second TTFT and GPU .788→2.737 GHz, maximum 64°C. These short controls did not reproduce the reported ordinary 55–66 slowdown. Next qualification is representative approximately 44k public context with trustworthy native counters; neither late fast chunks nor responsive software proves the user's floor restored.
