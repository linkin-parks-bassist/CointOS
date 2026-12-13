---
status: green
revised_at: "2026-12-13T08:54:20+00:00"
---

The Qwen4 release is inactive. [[global:how/to/run/custom/gufo/flash-next/on/halomit.md]] describes the live Flash-Next service. The previous scheduler configuration and Qwen4 systemd drop-in are saved under `~/.local/state/cointos/gufo-return-20261213-qsHBZd/` as `cointel-before.json` and `90-native-qwen4.conf`.

The retained native release is `~/.local/state/cointos/qwen4-cutover-20261211T012151/native-release-mtp-reuse`, built from `qwen4-moe-dispatch` commit `f029a5d` with the gfx1151 ROCm 7.14.0 SDK and pinned llama.cpp 59b716523 donor. The bridge SHA-256 is `fceee224b121dcd3020291ac81d0c61ccb4e3585ed2ee09d78308e791e134c12`. It uses its own Python source with the sibling `native-release-fast-enable` venv. [[/home/david/.local/state/cointos-health/.knowledge:what/is/the/local/inference/deployment/on/halomit.md]] owns live routing and service defaults.

MTP proposes deterministic IDs. The verifier samples the target row for each reached position and accepts the draft ID when the draw matches. The first differing draw or final bonus is the next pending token. Unreached rows consume no random draws. The bridge keeps resident RNG and pending state through owner switches. Greedy verification without penalties can use GPU argmax. The default sampling path returns a 32-bit ID per verified row. The initial prefill, history penalties, unbounded top-k and top-k above 64 still use host logits. `QWEN_NATIVE_CPU_SAMPLING=1` forces the reference path. See `native/SAMPLING.md` and `native/serve_bridge.cpp`. The service sets `QWEN_NATIVE_NO_HC_Q8=1`, keeps VMM off and uses `QWEN4_PREFILL_CHUNK=256`.

[[how/fast/is/gpu/sampling/for/qwen4/mtp/on/strix/halo.md]] owns GPU and CPU decode comparisons, acceptance rates and replay checks. [[does/combining/routed/and/shared/experts/speed/up/qwen4/decode/on/strix/halo.md]] owns the combined expert kernels. [[does/reusing/mtp/state/speed/up/qwen4/decode/on/strix/halo.md]] owns cached draft inputs, GDN state selection, the paired benchmark and live scheduler checks. [[when/does/qwen4/decode/reach/100/tokens/per/second/on/strix/halo.md]] separates fresh generation, near-verbatim copying and tested rewrites, and covers draft tuning.

The Qwen4 scheduler configuration uses the `cointos-native-qwen4-sampled-v1` namespace. The release reuses the 16 GiB `native-release-sampled-mtp-fusion/snapshots` directory by symlink and the same per-user shared-memory resident directory. GPU checkpoints without host logits are usable for suffix replay. Exact-end rewinds skip such points to obtain a distribution from an earlier anchor. Benchmarks disable resident persistence. A restored owner can occupy the initial arena, so a subsequent direct request must allocate a draft cache with its private trunk. Loaded weights count once for admission. Logical history and explicit holds remain authoritative.

[[how/does/the/scheduler/restore/portable/inference/snapshots.md]] owns exact-prefix restoration. [[how/does/the/scheduler/snapshot/idle/agents/and/interrupted/generation.md]] owns idle capture and reclamation. Earlier `native-release-idle-prefix-replay/check_idle_rewind.py` qualified 811 retained and 33 prefilled tokens with 64 matching outputs across replacement. That result applies to the earlier bundle.

Proof:

```bash
printf '%s  %s\n' fceee224b121dcd3020291ac81d0c61ccb4e3585ed2ee09d78308e791e134c12 "$HOME/.local/state/cointos/qwen4-cutover-20261211T012151/native-release-mtp-reuse/bin/qwen4_serve" | sha256sum --check
```
