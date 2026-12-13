---
status: green
revised_at: "2026-12-13T04:49:41+00:00"
---

On halomit the Qwen4 MTP verifier spends about 1.07 ms per generated token on CPU selection when it copies 248,320 logits per row and uses the CPU top-k sampler. The GPU sampler in `qwen4-moe-dispatch` at `db98a76` ranks, filters and samples all target rows in one HIP launch after vocabulary projection. Each row returns four bytes instead of 993,280. The host still verifies proposals. See `native/gpu_sampling.hip.inc` and `native/SAMPLING.md`.

A single warmed model load alternating the CPU and GPU paths on matched requests measured 68.17 and 75.66 median tokens/s (+11.0%). The GPU won all twelve pairs. Code and prose prompts each ran with six seeds and 128 generated tokens at temperature 0.6, top-p 0.95 and top-k 40. Timing covers the 127 intervals from first through last emission. All token ID hashes matched. Both paths accepted 720 of 1,234 proposals. The test bridge uses a file switch before each request in place of the production environment toggle. It links the production kernel and engine objects.

Separate model loads in CPU/GPU/GPU/CPU order gave 68.12 and 71.16 median tokens/s. The two GPU blocks varied from 75.42 to 62.52, and the GPU won six pairs. Greedy measured 77.17 tokens/s and accepted 58.94% of proposals against 58.35% for sampling. Greedy follows different token sequences. Use the alternating run for the sampler comparison.

Evidence under `~/.local/state/cointos/q4-gpu-sampling-20261213/` includes `BENCHMARK.md`, `build_pair.sh`, `paired.py`, `paired.jsonl` and `bench.jsonl`. The earlier `q4-fusion-20261213/bench.jsonl` isolates the expert and attention fusions at `39c1a82` with CPU sampling (59.20 → 68.11 tokens/s).

Releasing and rebinding an owner every 32 tokens also gave identical CPU and GPU streams at each matched prefill split. Changing the cached prefix length changed both paths' seeded outputs. Compare identical prefill boundaries before attributing differences to sampling.

Proof:

```bash
python3 - <<'PY'
import json, pathlib, statistics
p = pathlib.Path.home()/'.local/state/cointos/q4-gpu-sampling-20261213/paired.jsonl'
rows = [json.loads(s) for s in p.read_text().splitlines()]
def arm(m):
    return {(r['prompt'],r['seed']):r for r in rows if r.get('mode')==m}
a,b=arm('cpu'),arm('gpu')
assert len(a)==len(b)==12
for k in a:
    assert a[k]['tps'] < b[k]['tps']
    assert all(a[k][f]==b[k][f] for f in ('sha256','proposed','accepted','steps'))
assert [round(statistics.median(r['tps'] for r in v.values()),2) for v in (a,b)]==[68.17,75.66]
assert [sum(r[f] for r in a.values()) for f in ('accepted','proposed')]==[720,1234]
d={(r['prompt'],r['prefix'],r['resident']):r['sha256'] for r in rows if 'resident' in r}
assert len(d)==8 and all(d[i,j,'cpu']==d[i,j,'gpu'] for i,j,_ in d)
PY
```
