---
status: green
revised_at: "2026-12-13T05:33:22+00:00"
---

Median sampled decode rose 3.79% on halomit. Code went from 78.82 to 81.28 tokens/s and prose from 76.35 to 79.02. Aggregate throughput rose from 77.53 to 80.19 tokens/s. Verification took 11.04 ms per generated token against 11.46. Both paths accepted 720 of 1,234 proposals. All 1,536 timed output tokens matched the archived `q4-wave-route-20261213` run by hash. The four resident replays matched across both paths, including release and rebind every 32 tokens.

At two or three tokens the native Qwen4 path in `qwen4-moe-dispatch` commit `ddf1cb9` uses five GPU launches per eligible layer before the residual update. `batch_router_pack` combines router scores, the shared gate and Q8_1 input packing. [[does/fusing/expert/routing/speed/up/qwen4/mtp/verification/on/strix/halo.md]] explains how the second launch selects and groups experts. `batch_moe_joint` uses a common gate/up launch, packs all nine hidden vectors per token together, then projects routed and shared outputs in one down launch. Each workgroup handles two output rows. Compared with `c9fb8c1`, each eligible layer saves five launches. Layers 1 through 39 have matching down types in Q4_K_M, so a qualifying all-logit verification packet saves 195. Layer zero, diagnostic taps and mixed formats use separate projections.

The two- and three-token device tests compared router scores, Q8_1 inputs, gate/up activations, down packs and Q4_K and Q6_K outputs bitwise. On a synthetic Q4_K workload with four common experts, median projection time including router scoring and packing fell from 144 to 129 µs at two tokens and 192 to 172 µs at three. Fixed-size recurrent updates were slower in the isolated probe and remain outside the build.

The paired benchmark used one warmed engine with a test-only switch, alternating the original and combined paths across six seeds and two short prompts. Each timed run covers the 127 intervals between 128 emitted tokens. Sampling used temperature 0.6, top-p 0.95 and top-k 40 with MTP. Evidence under `~/.local/state/cointos/q4-joint-experts-20261213/` includes `paired.py`, `paired.jsonl`, `paired-summary.json`, `profile.txt`, `joint.log`, `micro.txt` and `gp.txt`.

Five 192-token scheduler runs on a different prompt (`multichunk*.json`) measured 79.04 median decode tokens/s, range 72.24–80.76. With seed 558, three matched the prior release and two shared a different continuation from token 16. All reported three cached tokens and 32 prefilled. This precedes the 128-token step boundary. In `split.jsonl` both kernel paths produced identical IDs in ten matched 32-token replays. Changing prefill boundaries altered output but did not reproduce the second live continuation. The cause remains open. Compare the actual restored snapshot state and first differing target row if investigating seed reproducibility. The isolated speed comparison controls for token sequence.

The combined path won twelve of twelve pairs with matched output hashes and median throughput of 80.19 against 77.26 tokens/s.

Proof:

```python3
import json, pathlib, statistics
rows = [json.loads(s) for s in (pathlib.Path.home()/'.local/state/cointos/q4-joint-experts-20261213/paired.jsonl').read_text().splitlines()]
def arm(m):
    return {(r['prompt'], r['seed']):r for r in rows if r.get('mode')==m}
a,b=arm('baseline'),arm('joint')
assert len(a)==len(b)==12
assert all(a[k]['tps']<b[k]['tps'] and a[k]['sha256']==b[k]['sha256'] for k in a)
assert [round(statistics.median(r['tps'] for r in v.values()),2) for v in (a,b)]==[77.26,80.19]
```
