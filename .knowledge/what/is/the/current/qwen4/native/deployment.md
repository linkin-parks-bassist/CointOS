---
status: green
revised_at: "2026-12-11T22:37:59+00:00"
---

The production drop-in `~/.config/systemd/user/cointos-inference.service.d/90-native-qwen4.conf` selects `native-release-idle-checkouts/launcher.sh` under `~/.local/state/cointos/qwen4-cutover-20261211T012151/`. The immutable source combines Qwen4 kernels at `2273939`, snapshot bridge `5eb7f6e`, and serving Python `f2fed76`; scheduler source is `58c550ad`. Bridge SHA-256 is `6b159da10d95296eb2051981a00519e90580ff73c1399795a1add5316099d906`. `MANIFEST.json` records build inputs. PYTHONPATH points to the bundle's `source/serve`, and its launcher reuses the `native-release-fast-enable` venv. The previous bundle is `native-release-prefix-checkpoints`.

Four scheduler aliases share the engine at context 262144 with MTP, resident switching and decode quanta at most 32 tokens. Native prefill packets use `QWEN4_PREFILL_CHUNK=256`. VMM remains off. Complete file snapshots use the bundle's durable `snapshots/` store, bounded by 16 GiB and 64 handles. Loaded weights are advertised resident to avoid subtracting their memory twice at admission. Retained private sessions permit local operational snapshots even with diagnostics disabled; explicit completed-turn discard disables them. User holds remain authoritative.

The combined build is in its declared deployment/qualification window. Exact rewind and durable restore across actual engine replacement remain pending; existing workers and sessions are preserved. Do not infer runtime readiness from the drop-in alone.

[[how/does/the/scheduler/restore/portable/inference/snapshots.md]] owns the engine-neutral restoration contract. [[how/does/the/scheduler/snapshot/idle/agents/and/interrupted/generation.md]] owns idle commands, cancellation settlement, initial checkouts and pressure reclamation. Logical persistent-context expiry remains 900 seconds independently of cache lifetime.

The previous checkpoint build qualified an 843-token synthetic prompt: 41 ms rewind, 33-token changed-suffix prefill, 225,296,356-byte snapshot saved in 69 ms and restored after eviction in 383 ms with zero prefill. All 64 generated token IDs matched, and rewind matched fresh prefill with identical batch boundaries after clearing discarded attention rows. These measurements belong to the previous build until the combined build passes its own fixtures.

Focused scheduler qualification passes 82 tests plus two subtests; another broader group passes 85 functional checks with one existing 100 ms timing-budget overrun. The latest changed serving-info/transport group passes 33 tests; the preceding complete serving suite passed 128 tests plus 105 subtests. Slow native injection checks pass both reasoning and text boundaries while protecting tool protocol. These checks do not establish representative long-context throughput or VMM numerical parity.

[[why/does/qwen4/decode/slow/down/during/long/prefill.md]] owns earlier throughput comparisons; [[where/does/single/token/qwen4/decode/spend/time/on/strix/halo.md]] owns earlier kernel measurements.
