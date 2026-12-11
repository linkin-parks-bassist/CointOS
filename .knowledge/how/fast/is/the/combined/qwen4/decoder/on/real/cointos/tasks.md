---
status: green
revised_at: "2026-12-11T03:45:09+00:00"
---

The staged `native-release-9b99a37` combines the fast matrix operators for speculative verification with shared-key attention for single-token decode. The source is `9b99a37c63118f8b56966d6f55e1efd68d15d561`, bridge SHA-256 `a55fdec1fb58ab4e0c035ed72df56bd92ed29b522bef0831f5af6e631cbe8c00`. Its launcher sets `QWEN_NATIVE_VERIFY_OPERATORS=1` and `QWEN_NATIVE_QSA_SHARED_KEYS=1`, uses the existing model and starts on port 8123 by default. [[what/is/the/current/qwen4/native/deployment.md]] owns production status.

**Head-to-head with llama.cpp.** An isolated CointOS scheduler ran identical public requests with one lane, context 8192 and the same Q4_K_M model. The comparison counts all committed output tokens divided by decode seconds. Each row has one completed run per engine.

| Task | llama.cpp b12973 Vulkan tok/s | Native tok/s | Full request seconds, Vulkan / native |
|---|---:|---:|---:|
| Source review, speculation off | 47.34 | 48.09 | 6.98 / 11.03 |
| Source review, speculation on | 61.67 | 39.95 | 6.92 / 9.98 |
| Launcher comment edit, speculation on | 105.90 | 116.36 | 4.30 / 4.50 |
| Two-change edit, speculation on | 90.32 | 103.53 | 5.04 / 4.74 |

On the comment edit Vulkan accepted 330 of 396 proposals and generated 366 tokens in 3.456 decode seconds. Both engines returned byte-exact files for the two-change edit. The native and Vulkan reviews generated different lengths. Receipts are in `followon/verify-row-cost.kRAGWS/llama-head-to-head.oewllL/`.

**Native-only comparison.** One lane in an isolated CointOS scheduler processed three public tasks with MTP enabled and 32-token quanta. Both settings used the same binary. Rates pool committed outputs over decode seconds across two complete suites per setting, in baseline/combined/combined/baseline order. Two interrupted attempts were excluded. The second combined suite exercised the staged launcher.

| Task | Prompt / output tokens | Baseline → combined decode tok/s | Mean full request time |
|---|---:|---:|---:|
| Launcher comment edit | 470 / 366 | 62.70 → 97.95 | 8.78 → 6.18 s |
| Two-change launcher edit | 490 / 377 | 57.78 → 91.70 | 7.99 → 7.33 s |
| Original source review | 3944 / 104 | 40.07 → 39.27 | 10.98 → 14.28 s |

All four suites matched every control frame and all 847 generated IDs. The first edit preserved the commands but dropped one extra comment in both arms. The two-change edit returned the exact requested file. The review returned four correct launch parameters and a regression check. History-based proposals accelerate the edits; the same gain has not been established for original generation.

With drafting disabled in both arms, the 3944-token review on the staged binary gave 37.48→42.59 fresh tok/s in one pair. All 100 IDs and the input frames matched. The qualified scalar work and longer trials are in [[does/sharing/attention/keys/across/query/heads/speed/up/qwen4/decode/on/strix/halo.md]]. The separately tested [batched attention experiment](does/sharing/cache/tiles/speed/up/the/qwen4/batched/verifier/on/strix/halo.md) is excluded from this build.

Under the cutover directory, `followon/verify-row-cost.kRAGWS/combined-winners/pooled.json` contains individual decode and wall times, output/trace hashes and flags in the companion `summary.json`. The `raw/` directory contains the matched draft-disabled trial.
