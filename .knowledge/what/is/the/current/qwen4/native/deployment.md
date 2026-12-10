---
status: green
revised_at: "2026-12-10T23:58:05+00:00"
---

Cointel serves bespoke native Qwen4 on `127.0.0.1:8731`, configured for 262144 tokens. `cointos-inference.service.d/90-native-qwen4.conf` starts `~/.local/state/cointos/qwen4-cutover-20261211T012151/native-release-3075cb6/launcher.sh`. Native source is `3075cb69f3df68304582b8d41a525c6ac385a9e5`; `bin/qwen4_serve` SHA-256 is `aca4812d1dd0df23c626c782d4a82d9259935bc9fe92bf2f71a2bbc440b1e2f9`. The release contains frozen Python `cb501f5`, its own environment, manifest and the pinned gfx1151 SDK reference.

The `gufo_custom`, `local`, `local_cointelpersonal` and `local_cointelprofessional` bindings use step mode, `cointos_scheduler.control_socket`, HTTP `/control`, shared pool `local-gpu` and namespace `cointos-native-qwen4`. All three Coins were resumed after live model metadata, a completion and scheduler/controller health passed. The first real Coin request established resident ownership and advanced prefill through the new backend.

Sampling constraint: the native control surface accepts `temperature`, `top_p`, `top_k`, `min_p` and `seed` only. It rejects non-zero `presence_penalty` or `frequency_penalty` and any `repeat_penalty` other than 1 with `provider.invalid-request` before generation. The scheduler forwards `body_defaults` verbatim, so a local step binding should not carry the legacy Halogen values; the cutover initially kept `presence_penalty: 0.4` and `repeat_penalty: 1.05` in three bindings and every local turn failed on 11 December until they were removed. `control_socket` now caches a rejection per engine identity and retries with the neutral value, recording an `inference.setting_adjusted` receipt, so a legacy value degrades instead of killing the turn.

CointOS owns scheduling and resident retention; the engine binds retained state without bulk KV transfer. The configured path uses 128-token prefill packets, ported Q4/Q6 matrix operators, packet-wide QSA pool padding and stock-ordered index scoring, including committed small tails. Trunk sampling is enabled; MTP and VMM prefix snapshots remain off. Four aliases share one bound engine slot, not four simultaneous model lanes.

Numerical qualification includes shape-matched graph-disabled pinned-HIP logits and two greedy continuations at populated depth 16896, plus the indexed 128-to-16 tail at prefix4096. The release family passed 122 CPU tests and the real scheduler step/tool-result smoke. Allocated capacity 262144 is not full populated-256k numerical or performance qualification. Raw receipts live under the cutover directory's `followon/`; the manifest records exact flags and source hashes.

`native-deployment-3075cb6-20261211/` retains the prior scheduler configuration and inference drop-ins. Rollback is the previous Qwen4 Vulkan server, not QFN. The cancelled QFN switchback remains disabled; never execute its old restore script under that cancelled plan.
