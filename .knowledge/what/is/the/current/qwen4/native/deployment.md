---
status: green
revised_at: "2026-12-11T03:32:41+00:00"
---

Production serves native Qwen4 from `native-release-fast-enable` under `~/.local/state/cointos/qwen4-cutover-20261211T012151/`. The deployed source is `1c70bc6ef05f03eca52caf051f978a6bf8a59631`, binary SHA-256 `a0b9c245d35ac687c9533d998ba2e33d3409a9b969f9a57eda0109bbad66dd37`. The deployment receipt is `fast-enablement-20261211/receipt.json`. Four scheduler aliases share one engine lane with context 262144, chunked scheduling, resident cache switching and MTP enabled. Scheduler decode turns use up to 32 tokens. Cointelamateur, Cointelpersonal and Cointelprofessional are under David’s explicit pause. The controller confirmed all three paused and the local GPU admission pool had zero active or queued jobs at 13:51 Sydney on 11 December. Preserve those holds until David requests resume. VMM snapshots are off. The previous Vulkan release and configuration are the rollback.

The release includes defaults-first optional settings, native sampling penalties, resident draft inheritance, the routed and dense prefill operators, packet-sized QSA pooling, ordered index scores and scalar/draft masked-tile skipping. Resident admission counts loaded weights once. Administrator defaults select greedy decoding and neutral penalties.

A managed agent completed a genuine tool call at roughly 33 decode tokens/s at 18–20k populated tokens, with retained-cache reuse and prefill around 265 tokens/s. A separate public launcher-edit request through the live scheduler decoded 366 tokens at 61.9 tokens/s. [[why/does/qwen4/decode/slow/down/during/long/prefill.md]] owns the comparison with the archived 120 tokens/s run, isolated candidates, exactness checks and evidence paths.

The staged `native-release-9b99a37/` combines the fast verifier operators and single-token shared-key attention in one binary. `MANIFEST.json` identifies the binary, environment and Python dependencies. Its launcher defaults to the isolated port 8123. Qualification is owned by [[why/does/qwen4/decode/slow/down/during/long/prefill.md]].

The scalar masked-tile fixture covers 40 finite-cache cases and 163,840 output values. Nonfinite and signed-zero cases require separate qualification. The long-prefill and scheduler tests establish their specific shapes and paths. The deployed binary also runs the historical single-sequence greedy fixture at a median 50.63 tokens/s with its draft disabled. [[where/does/single/token/qwen4/decode/spend/time/on/strix/halo.md]] owns the matched measurements.
