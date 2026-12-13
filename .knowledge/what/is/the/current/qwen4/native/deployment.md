---
status: green
revised_at: "2026-12-13T04:34:12+00:00"
---

The active native release is `~/.local/state/cointos/qwen4-cutover-20261211T012151/native-release-sampled-mtp-fusion`, built from `qwen4-moe-dispatch` commit `39c1a82` with the gfx1151 ROCm 7.14.0 SDK and pinned llama.cpp 59b716523 donor. The bridge SHA-256 is `9ac94c74849bc12fa143117a68e07b461e35e9311f517b344178ebb980279ae9`. It uses its own Python source with the sibling `native-release-fast-enable` venv. [[/home/david/.local/state/cointos-health/.knowledge:what/is/the/local/inference/deployment/on/halomit.md]] owns live routing and service defaults.

MTP proposes deterministic IDs. The verifier samples the target row for each reached position and accepts the draft ID when the draw matches. The first differing draw or final bonus is the next pending token. Unreached rows consume no random draws. The bridge keeps resident RNG and pending state through owner switches. Greedy verification without penalties can use GPU argmax. Sampling reads target rows back to the host. See `native/SAMPLING.md` and `native/serve_bridge.cpp`. The service sets `QWEN_NATIVE_NO_HC_Q8=1`, keeps VMM off and uses `QWEN4_PREFILL_CHUNK=256`.

On halomit, `serve/bench_sampled_mtp.py` measured 59.20 → 68.11 sampled and 75.32 → 77.28 greedy tokens/s with decode fusions disabled → enabled. Each median covers two short prompts and three seeds, 128 tokens per stream, timed first through last emission after warmup. All twelve paired ID hashes matched. Separate runs in fixed order cannot isolate clock effects. These figures exclude scheduler and prefill costs and do not measure pipeline stalls. Evidence lives in `~/.local/state/cointos/q4-fusion-20261213/bench.jsonl`, with `direct.json`, `scheduler.json` and `checks.json` for serving checks. The separate authenticated scheduler run in `multichunk.json` produced 192 tokens in 3.086 s of reported decode time (62.21 tokens/s) with service defaults.

The scheduler uses the `cointos-native-qwen4-sampled-v1` namespace. The release has its own 16 GiB snapshot budget and a separate per-user shared-memory resident directory. Benchmarks disable resident persistence. A restored owner can occupy the initial arena, so a subsequent direct request must allocate a draft cache with its private trunk. Loaded weights count once for admission. Logical history and explicit holds remain authoritative.

[[how/does/the/scheduler/restore/portable/inference/snapshots.md]] owns exact-prefix restoration. [[how/does/the/scheduler/snapshot/idle/agents/and/interrupted/generation.md]] owns idle capture and reclamation. Earlier `native-release-idle-prefix-replay/check_idle_rewind.py` qualified 811 retained and 33 prefilled tokens with 64 matching outputs across replacement. That result applies to the earlier bundle.


Proof:

```bash
printf '%s  %s\n' 9ac94c74849bc12fa143117a68e07b461e35e9311f517b344178ebb980279ae9 "$HOME/.local/state/cointos/qwen4-cutover-20261211T012151/native-release-sampled-mtp-fusion/bin/qwen4_serve" | sha256sum --check
```
