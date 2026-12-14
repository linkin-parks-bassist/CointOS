---
status: green
revised_at: "2026-12-14T12:41:38+00:00"
---

`cointos-inference` runs Qwen4-35B-A3B-Q4_K_M with MTP on 8731. The `90-native-qwen4.conf` drop-in launches `~/.local/state/cointos/qwen4-live-bJDclz/start`. That directory holds the prior Halogen QFN scheduler config in `before.json`, deployed `after.json` and probe results. All four local routes use native steps at 262144 tokens. [[why/are/local/qwen/replies/slow/during/reasoning.md]] owns effort caps and sampling.

The retained native release is `~/.local/state/cointos/qwen4-cutover-20261211T012151/native-release-progress`, built from `qwen4-moe-dispatch` commit `f303f3f` with the gfx1151 ROCm 7.14.0 SDK and pinned llama.cpp 59b716523 donor. The bridge SHA-256 is `27a9c88f7005b8f298ec4d776f884133cb3e76206293ae1bd3e27bc37016136f`. It uses its own Python source with the sibling `native-release-fast-enable` venv.

MTP proposes deterministic IDs. The verifier samples the target row for each reached position and accepts the draft ID when the draw matches. The first differing draw or final bonus is the next pending token. Unreached rows consume no random draws. The bridge keeps resident RNG and pending state through owner switches. Greedy verification without penalties can use GPU argmax. The default sampling path returns a 32-bit ID per verified row. The initial prefill, history penalties, unbounded top-k and top-k above 64 still use host logits. `QWEN_NATIVE_CPU_SAMPLING=1` forces the reference path. See `native/SAMPLING.md` and `native/serve_bridge.cpp`. The service sets `QWEN_NATIVE_NO_HC_Q8=1`, keeps VMM off and uses `QWEN4_PREFILL_CHUNK=256`.

[[how/fast/is/gpu/sampling/for/qwen4/mtp/on/strix/halo.md]] owns GPU and CPU decode comparisons, acceptance rates and replay checks. [[does/combining/routed/and/shared/experts/speed/up/qwen4/decode/on/strix/halo.md]] owns the combined expert kernels. [[does/reusing/mtp/state/speed/up/qwen4/decode/on/strix/halo.md]] owns cached draft inputs, GDN state selection, the paired benchmark and live scheduler checks. [[when/does/qwen4/decode/reach/100/tokens/per/second/on/strix/halo.md]] separates fresh generation, near-verbatim copying and tested rewrites, and covers draft tuning.

The Qwen4 scheduler configuration uses the `cointos-native-qwen4-effort-v1` namespace. The launcher sources `native-release-mtp-reuse/env.sh` and reuses the 16 GiB `native-release-sampled-mtp-fusion/snapshots` directory by symlink and a separate `/dev/shm/qwen4-effort-1000` resident directory. GPU checkpoints without host logits are usable for suffix replay. Exact-end rewinds skip such points to obtain a distribution from an earlier anchor. Benchmarks disable resident persistence. A restored owner can occupy the initial arena, so a subsequent direct request must allocate a draft cache with its private trunk. Loaded weights count once for admission. Logical history and explicit holds remain authoritative.

[[how/does/the/scheduler/restore/portable/inference/snapshots.md]] owns exact-prefix restoration. [[how/does/the/scheduler/snapshot/idle/agents/and/interrupted/generation.md]] owns idle capture and reclamation. For Qwen4 memory accounting, compare qwen4_serve DRM resident GTT in /proc/PID/fdinfo with GGUF RSS in smaps. File mappings overlap page cache. The 262144-token bridge reports 6777044992 bytes per resident state through /control info. Avoid adding this estimate to measured GPU residency.

Proof:

```bash
printf '%s  %s\n' 27a9c88f7005b8f298ec4d776f884133cb3e76206293ae1bd3e27bc37016136f "$HOME/.local/state/cointos/qwen4-cutover-20261211T012151/native-release-progress/bin/qwen4_serve" | sha256sum --check
```
