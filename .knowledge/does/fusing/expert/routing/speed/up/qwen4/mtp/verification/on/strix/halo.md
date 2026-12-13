---
status: green
revised_at: "2026-12-13T05:30:26+00:00"
---

The Qwen4 routing kernel on halomit uses one wave per token to select eight experts. At two or three tokens an expert can occur at most three times. One wave matches all winners in shared memory and compacts the groups in first-occurrence order. The routed and shared experts reuse one Q8_1 input pack. This removes two launches per layer, or 80 per qualifying verification pass. See `qwen4-moe-dispatch` commit `c9fb8c1`, `native/batch_moe.hip` and `native/engine.cpp`. The device test matched route IDs, scale bits and group membership in 1,024 cases.

The isolated test bridge selected the original and fused paths in alternating order in one warmed model load. It used the GPU sampler from [[how/fast/is/gpu/sampling/for/qwen4/mtp/on/strix/halo.md]], temperature 0.6, top-p 0.95, top-k 40, two short prompts and six seeds. Each run timed 127 intervals between 128 emitted tokens. Median decode improved from 77.15 to 78.53 tokens/s for code and 74.69 to 76.44 for prose. Aggregate throughput rose from 75.85 to 77.45 tokens/s. Median paired gain was 2.09%. Verification time per generated token fell from 11.76 to 11.47 ms. The output hashes covering 1,536 tokens and the acceptance counts (720 of 1,234 proposals) also matched the archived GPU runs in `q4-gpu-sampling-20261213/paired.jsonl`. All four matched resident replays agreed, including release and rebind every 32 tokens.

Evidence lives under `~/.local/state/cointos/q4-wave-route-20261213/` in `route.log`, `paired.py`, `paired.jsonl`, `paired-summary.json` and `profile.txt`. The instrumented warm-up covers eight verification packets. Its average 23.95 ms per packet includes 5.07 ms for routed gate/up with input packing, 3.11 ms for routed down with packing, 5.02 ms for recurrent layers and 4.23 ms for hyper-connection mixing. A packet can yield multiple tokens.

The separate synthetic gate/up probe in `probe.hip` timed fixed group counts and one to eight waves per workgroup with four shared experts. Across `probe.txt` and `probe2.txt`, two waves lowered median kernel time from about 72 to 71 µs for two tokens and 98 to 96 µs for three. These measurements cover only gate/up. [[does/combining/routed/and/shared/experts/speed/up/qwen4/decode/on/strix/halo.md]] owns the combined expert kernels and their end-to-end results.

All twelve paired runs preserved the output hashes and ran faster, with median decode rising from 75.55 to 77.46 tokens/s (+2.53%).

Proof:

```python3
import json, pathlib, statistics
rows = [json.loads(s) for s in (pathlib.Path.home()/'.local/state/cointos/q4-wave-route-20261213/paired.jsonl').read_text().splitlines()]
def arm(m):
    return {(r['prompt'], r['seed']):r for r in rows if r.get('mode')==m}
a,b=arm('baseline'),arm('wave')
assert len(a)==len(b)==12
assert all(a[k]['tps']<b[k]['tps'] and a[k]['sha256']==b[k]['sha256'] for k in a)
assert [round(statistics.median(r['tps'] for r in v.values()),2) for v in (a,b)]==[75.55,77.46]
```
