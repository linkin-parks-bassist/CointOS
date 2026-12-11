---
status: green
revised_at: "2026-12-11T22:54:34+00:00"
---

Production uses `~/.config/systemd/user/cointos-inference.service.d/90-native-qwen4.conf` to select `native-release-idle-prefix-replay/launcher.sh` under `~/.local/state/cointos/qwen4-cutover-20261211T012151/`. Its immutable source combines kernel objects at `2273939`, bridge/serving source `99048a3` and scheduler cache logic `124df191`. Bridge SHA-256 is `bf62b8d15ef1ef8126b264ab8a679250f670a4e54df80cc1445123cf33eaf65b`. `MANIFEST.json` records inputs. PYTHONPATH points to the bundle's `source/serve`; the launcher reuses the `native-release-fast-enable` venv. The prior release is `native-release-idle-checkouts`.

Four scheduler aliases share the engine at context 262144 with MTP, resident switching and decode quanta at most 32 tokens. `QWEN4_PREFILL_CHUNK=256` sets native prefill packets. VMM remains off. The durable snapshot store remains `native-release-idle-checkouts/snapshots/`, preserving existing handles across deployment, bounded by 16 GiB and 64 handles. Loaded weights are advertised resident so admission subtracts their memory once. Retained private sessions permit local operational caches with diagnostics disabled; completed-turn discard disables them. Explicit holds remain authoritative.

All three existing native residents survived the follow-up engine replacements, with native sessions and holds preserved. Eligible idle capture commands were refreshed through `cache_snapshots.request` at bridge upgrade so new receipts include saved rewind offsets. Live native workloads continue decoding; cache data never becomes logical conversation history.

[[how/does/the/scheduler/restore/portable/inference/snapshots.md]] owns exact-prefix restoration, optional saved `rewind_prefixes` and complete KV/recurrent state. [[how/does/the/scheduler/snapshot/idle/agents/and/interrupted/generation.md]] owns idle commands, cancellation settlement, initial checkouts and pressure reclamation. Persistent-context expiry remains 900 seconds separately from cache lifetime. Missing compatible state or changes to early tokens require causal suffix rebuilding.

Current hardware qualification saves a 907-token idle snapshot after generation, physically evicts the source and changes the next prompt to 844 tokens. Using only that idle snapshot's saved guard, restoration retains 811 tokens and prefills 33. All 64 generated IDs match fresh prefill with identical batching. Across actual engine replacement, restore plus rewind takes 458 ms and again matches all 64 IDs. `check_idle_rewind.py` and `idle-rewind-{prepare,restore}-metrics.json` in the bundle reproduce this bounded check. Live qualification also resumed a 208,861-token production prompt with only 42 prefilled tokens and subsequent decoding.

The prior bundle's `replay-metrics.json`, `durable-metrics.json` and `live-idle-metrics.json` retain complete-restore checks with zero prefill, exact 64-token replay across eviction/replacement, and a live 837-token prompt requiring only 32 repeated prefill tokens. These are bounded correctness checks, not general throughput or VMM numerical parity.

Changed-path qualification passes 32 scheduler tests plus four subtests and 33 serving control/transport tests. Other focused suites cover private caches, concurrent holds, expiry and pressure; slow native injection checks cover reasoning/text with safe tool boundaries. Some existing quick fixtures exceed the 100 ms timing budget. [[why/does/qwen4/decode/slow/down/during/long/prefill.md]] owns earlier throughput comparisons.
