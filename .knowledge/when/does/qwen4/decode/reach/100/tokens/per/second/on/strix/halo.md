---
status: green
revised_at: "2026-12-13T06:06:48+00:00"
---

On halomit, sampled Qwen4-35B-A3B-Q4_K_M decode exceeded 100 tokens/s when editing an existing Python file. Across three exact edits (1,454–1,457 generated tokens), the median was 153.82 tokens/s. Fresh writing stayed below 100. In 512-token tests with thinking disabled per request, visible Python generation reached 85.26 median tokens/s and prose reached 69.55. With default thinking enabled, those same two prompts spent the entire 512-token allowance on reasoning, at 85.08 and 75.54 median tokens/s respectively.

For `qwen4-moe-dispatch` at `f029a5d`, the live scheduler ran three seeds (100–102) per prompt at temperature 0.6, top-p 0.95 and top-k 40. `cointos_scheduler/control_socket.py` reports completion tokens and decode milliseconds separately from prefill. Each code-edit request renamed a function and changed two defaults in `serve/bench_sampled_mtp.py`. All three responses reproduced the entire edited file exactly inside a Markdown fence. Long runs of unchanged code let `native/mtp-policy.h` propose up to 15 tokens at a time from previous text. The target still verifies them.

On the two original short prompts, a separate offline screening run tested 12 draft configurations with seed 100 and 128 output tokens per prompt. It varied the number of draft vocabulary rows (16,384 to 248,320), proposal sampling with previewed uniforms, confidence gate and maximum draft depth. Full target sampling stayed enabled. The best aggregate was 83.02 tokens/s with 32,768 draft rows versus 80.83 for the production configuration. All eleven alternatives changed both fixed-seed output hashes. None was deployed. The [paired verification benchmark](does/reusing/mtp/state/speed/up/qwen4/decode/on/strix/halo.md) remains the speed comparison with identical outputs.

Evidence in `~/.local/state/cointos/q4-draft-sweep-20261213/` includes `live.py`, `visible.py`, `source.py`, per-request JSON, `paired.py`, `bench_engine.cpp`, `bench_draft.cpp` and `paired.jsonl`.

Proof:

```python3
import json, pathlib, statistics, re
root=pathlib.Path.home()/'.local/state/cointos/q4-draft-sweep-20261213'
trial=list(map(json.loads,(root/'paired.jsonl').read_text().splitlines()))
assert len(trial)==24 and all(r['tokens']==128 and r['tps']<100 for r in trial)
assert all(r['match']==(r['mode']==[248320,0,0.92,2]) for r in trial)
expected=(root/'source.py').read_text().replace('read_stats','read_mtp_stats').replace('default=3)','default=5)').replace('default=128)','default=256)').strip()
def rate(task,seed):
    d=json.loads((root/f'{task}-{seed}.json').read_text())
    n=d['usage']['completion_tokens']
    t=d['timings']
    assert n==t['predicted_n']
    m=d['choices'][0]['message']
    if task=='edit':
        assert d['choices'][0]['finish_reason']=='stop'
        assert any(x.strip()==expected for x in re.findall(r'\x60{3}(?:python)?\n(.*?)\x60{3}',m['content'],re.S))
    else:
        assert n==512
        assert bool(m.get('content'))==task.startswith('visible')
        assert bool(m.get('reasoning_content'))!=task.startswith('visible')
    return 1000*n/t['predicted_ms']
tasks=('code','prose','edit','visiblecode','visibleprose')
assert [round(statistics.median(rate(k,s) for s in range(100,103)),2) for k in tasks]==[85.08,75.54,153.82,85.26,69.55]
```
