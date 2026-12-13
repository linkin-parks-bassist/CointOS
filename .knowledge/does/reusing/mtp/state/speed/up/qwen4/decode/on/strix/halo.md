---
status: green
revised_at: "2026-12-13T05:55:00+00:00"
---

Reusing MTP state raised median sampled decode from 80.01 to 81.04 tokens/s (+1.28%) on halomit. All 12 pairs were faster. Aggregate throughput rose from 80.12 to 81.06 tokens/s. The code median went from 81.58 to 82.33 and prose from 78.76 to 79.94. Draft cache catch-up including stream synchronization fell from 0.285 to 0.100 ms per output token. Verification still takes 11.11 ms per token.

In `qwen4-moe-dispatch` commit `f029a5d`, two- and three-row device verifications with prefix snapshots alternate between two banks in the existing GDN scratch buffer. Each layer reads the last committed row. A partial match selects the new row and copies the smaller PLE history, saving about 66 MB of recurrent-state copying. Serial execution, release and checkpoint paths first copy the selected row into the resident layout. For one GPU draft the initial cache entry already contains the pending input paired with the previous target hidden state. Multiple speculative rows still trigger cache rebuilds. `QWEN_NATIVE_NO_MTP_REUSE=1` disables both optimizations. See `native/mtp.md` and `serve/bench_sampled_mtp.py --compare-reuse`.

The isolated benchmark alternated a test-only switch on one warmed model across six seeds and two prompts using temperature 0.6, top-p 0.95 and top-k 40. Timing spans the 127 intervals per 128 output tokens. All 1,536 tokens matched the [combined expert baseline](does/combining/routed/and/shared/experts/speed/up/qwen4/decode/on/strix/halo.md) by hash. Both paths accepted 720 of 1,234 proposals. Four resident tests matched, including release and rebind every 32 tokens. Seven serialized engine state hashes matched across two of those cases.

Five scheduler probes on a separate prompt with seed 558 returned the same 192-token continuation at 84.93 median tokens/s (81.20–85.72). The continuation differed from both variants seen on the earlier deployment despite equal reported prefix lengths. Use the paired measurements for comparisons. The live prefix and seed reproducibility question remains open. Evidence under `~/.local/state/cointos/q4-mtp-reuse-20261213/` includes `paired.py`, `pair.cpp`, `paired.jsonl`, `paired-summary.json` and `multichunk*.json`.

Proof:

```python3
import json, pathlib, statistics
rows = [json.loads(s) for s in (pathlib.Path.home()/'.local/state/cointos/q4-mtp-reuse-20261213/paired.jsonl').read_text().splitlines()]
def arm(m):
    return {(r['prompt'], r['seed']):r for r in rows if r.get('mode')==m}
a,b=arm('baseline'),arm('reuse')
assert len(a)==len(b)==12
assert all(a[k]['tps']<b[k]['tps'] and a[k]['sha256']==b[k]['sha256'] for k in a)
assert [round(statistics.median(r['tps'] for r in v.values()),2) for v in (a,b)]==[80.01,81.04]
assert all(a[k][f]==b[k][f] for k in a for f in ('steps','accepted','proposed'))
def saved(m):
    return {(r['prompt'], r['prefix']):(r['sha256'],r['states']) for r in rows if r.get('resident')==m}
assert len(saved('baseline'))==4 and saved('baseline')==saved('reuse')
assert sum(len(v[1]) for v in saved('reuse').values())==7
```
