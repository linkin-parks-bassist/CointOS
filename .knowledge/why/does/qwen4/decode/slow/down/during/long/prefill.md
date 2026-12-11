---
status: green
revised_at: "2026-12-11T01:06:41+00:00"
---

The current native real-work throughput gap is under integration diagnosis. Do not attribute it to allocated capacity, repetition or hardware limits without a matched comparison. [[what/is/the/current/qwen4/native/deployment.md]] owns the live configuration and observed rates.

Two concrete differences exist between qualified native speculative paths and the live launch settings: `QWEN_NATIVE_VERIFY_SNAPSHOTS` and `QWEN_NATIVE_QSA_CHUNK_STAGE` are absent. In `engine.cpp`, the first enables saved recurrent/PLE boundaries for2/3-row verification. Without it, partial acceptance restores the old state and recomputes the accepted prefix. The second enables ordered staging instead of per-row full-stream waits in indexed batched attention. `QWEN_NATIVE_QSA_PACKET_POOLS` does not imply that path for speculative verification because it is restricted to committed prefill. Indexed2/3-row verification otherwise performs20/30 per-row stream waits plus10 layer-boundary waits. These are established dispatch differences, not measured causal shares.

The serving bridge additionally copies each selected vocabulary row to preserve the next uncommitted prediction. Scheduler quanta cap proposal length at their remaining token budget. Ordinary owner switching moves state ownership; same-owner selection does not copy GPU caches, and retained bonus predictions survive think boundaries. Non-neutral sampling penalties select the serial path. Content-free MtpStep phase accounting is available in diagnostic bridge4c3f3a6 to compare actual proposal, verification, selection, replay and catch-up costs; no model-kernel behavior changed.

The context auditf2a38d3 establishes that attention extent follows populated position, not the full allocated262144 capacity. It also excludes resident prompt duplication and a four-lane partition defect. Whole-turn reset has a separate fixed6,777,044,992-byte trunk clearing cost; resident select/prefill/think do not reset that arena each quantum. Four aliases share one engine lane.

Scalar attention and batched verification are different paths. Deployed1c70bc6 can skip wholly masked scalar/draft tiles; this does not change batched verification attention. Remaining attention work scales with populated extent, but no new kernel change should substitute for diagnosing integration differences. Another request's prefill can also delay decode on the shared GPU; distinguish active decode time from wall throughput.
