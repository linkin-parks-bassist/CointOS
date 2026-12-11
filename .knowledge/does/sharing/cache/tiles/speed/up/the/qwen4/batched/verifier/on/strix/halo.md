---
status: green
revised_at: "2026-12-11T03:29:27+00:00"
---

Keep `QWEN_NATIVE_QSA_VERIFIER_TILES` off for general serving. Native experiment `d350216` on `opti/verify-shared-kv` reuses each key tile across four heads for two-row verification. The WMMA implementation stages query fragments once per block, stages value stripes in local data share and packs two FP16 output fragments into each vector accumulator. The experiment applies to noncommitting verification and replay from a padded cache extent of 4096. [[does/sharing/attention/keys/across/query/heads/speed/up/qwen4/decode/on/strix/halo.md]] owns the single-token kernel.

On four real verifier calls of each width at 4096 cells, median whole-attention GPU time fell from 93.65 to 50.67 µs at two rows and from 153.92 to 122.58 µs at three. All 163,840 checked FP32 output words matched. A device fixture compared both implementations across six row counts (2, 3, 4, 5, 9, 17) and two populated extents (4096, 15872). All 6,640,960 words covering split partials, metadata and outputs matched.

Through an isolated CointOS scheduler with the scalar key-sharing flag enabled in both arms, a 3,944-token public runbook review produced the same 104 output IDs four times. The two runs per arm yielded 39.02 tok/s off and 30.85 on, calculated from committed outputs divided by total scheduler decode time. On a 15,640-token review, one pair gave 44.02 off and 44.78 on with the same 117 IDs. Measured kernel savings did not produce a consistent whole-task gain.

Under the cutover directory in [[what/is/the/current/qwen4/native/deployment.md]], `followon/verify-row-cost.kRAGWS/verify-release/summary.json` records individual rates, trace and response hashes, operator medians and fixture totals. The timed bridge SHA-256 is `ffc6525eedebdc47da033775baea924937db571f7a698b05b58835438d9b66fd`; the aligned-load spelling used in the source branch emits identical GPU instructions.
