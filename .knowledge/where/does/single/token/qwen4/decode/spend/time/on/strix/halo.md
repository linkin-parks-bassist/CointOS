---
status: green
revised_at: "2026-12-11T03:18:27+00:00"
---

CointOS's target-only baseline counts one freshly computed greedy output per single-sequence model step. With the production compute flags, Qwen4-35B-A3B-Q4_K_M, 262144 capacity and two warm-up tokens, sixteen uninstrumented steps took 342.83 ms at a 256-token prefix (46.67 tokens/s) and 366.23 ms at a 4,343-token public review prefix (43.69 tokens/s). Each step includes the full vocabulary output and host greedy selection. Prompt ingestion and scheduler time are excluded. Neither history proposals nor a draft model participate.

The archived 256-token checkpoint and seed give 50.63 tokens/s on the released engine and 50.83 on v20 with identical production flags. The 4,343-token public review checkpoint gives 43.59 on the release and 42.28 on v20. Both comparisons used capacity 4608, one lane, 64 greedy outputs, one full warm-up and three measured repeats per arm. All 64 output IDs matched for each pair. The original v20 archive measured 49.89, 49.92 and 48.83 tokens/s at the short prefix. The longer review runs slower in both engines.

At the review depth, a separate instrumented interval put routed/shared experts at 6.12 ms per token, attention at 5.41 ms, recurrent layers at 5.17 ms, hyper-connection mixing and residual combines at 4.83 ms and the vocabulary projection/readback at 2.06 ms. The timings come from different tokens than the throughput interval.

One step references 2.737 GB of encoded weights. Eight selected experts per layer account for 0.609 GB, the shared experts and router for 0.160 GB, hyper-connections for 0.687 GB, recurrent layers for 0.669 GB, vocabulary for 0.417 GB and attention for 0.181 GB. These are logical model bytes. Physical traffic additionally depends on caches, state reads/writes and kernel access. This Halo streamed two alternating 417 MB buffers at 228–230 GB/s. At 229 GB/s, one fetch of every encoded weight would take 11.95 ms (84 tokens/s before other work). 120 fresh tokens/s allows 8.33 ms and 1.91 GB at that rate.

[[does/sharing/attention/keys/across/query/heads/speed/up/qwen4/decode/on/strix/halo.md]] owns the exact attention speedup through the real scheduler. [[does/gufo/q8/speed/up/the/qwen4/layer/mixers/on/strix/halo.md]] owns the Q8 trade-off for the shared layer weights.

At the review checkpoint, capturing static layer sections in HIP graphs gave 43.75 versus 43.71 tok/s. Four independent projection waves per workgroup or two output rows per wave gave no measurable gain; four rows per wave regressed. Gufo quantized projection substitutions reached 44.41 versus 43.40 tok/s and changed free-running output. A fused routed/shared expert down projection kept the nine intermediate projections in shared memory through their weighted reduction. On top of four-head attention it gave 49.06→49.69 tok/s in the direct 4,343-token checkpoint test. All 7,946,240 teacher-forced logit words and 64 greedy IDs matched. This incremental 1.3% result is experimental. The comparisons are in `graph-review.log`, `reuse-review.log`, `projection-review.log` and `qsa-fused-down-review.log` alongside the baseline.

Under the cutover directory in [[what/is/the/current/qwen4/native/deployment.md]], `followon/verify-row-cost.kRAGWS/` contains `scalar-summary.json`, `serial-weights.json`, `historic-scalar/rates.json` and `historic-scalar/review-rates.json`. The native repository's `native/README.md` records the calibrated streaming sweep, and its top-level `README.md` owns the historical codec experiment.
