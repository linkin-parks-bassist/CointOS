---
status: green
revised_at: "2026-12-13T06:09:52+00:00"
---

Fresh sampled Python generation on halomit measured **85.26 tokens/s** and prose 69.55 (medians, three 512-token runs each, thinking off). With default thinking, these same prompts spent all 512 tokens reasoning at 85.08 and 75.54 tokens/s. Neither test establishes 100 tokens/s for new code. Report tested output separately from raw generation speed.

**Copy benchmark** — 153.82 tokens/s on a function rename and two default changes in `serve/bench_sampled_mtp.py`. In each result, 1,394 of 1,402 tokens of the returned Python file matched the original in contiguous runs of six or more (99.43%, Qwen4 tokenizer, Python SequenceMatcher with autojunk off). The overlap measures similarity, not actual acceptance. The engine can propose up to 15 tokens from prior text in `native/mtp-policy.h`. Label this result as copying when reporting throughput. David wants substantive coding work measured separately.

The live scheduler used Qwen4-35B-A3B-Q4_K_M at `f029a5d`, temperature 0.6, top-p 0.95 and top-k 40. The three-run tests used seeds 100–102. Rates use completion tokens and decode milliseconds from `cointos_scheduler/control_socket.py`, excluding prefill.

A weighted LRU cache rewrite required expiration, heap compaction and invalidation of stale deadlines. With thinking disabled the three answers shared 7.61–10.96% of their code tokens with the starter by the same metric. All failed at least one of eleven tests. Two returned cache metadata on lookup. The third mutated an OrderedDict while iterating during heap rebuilding. A default-thinking probe at seed 100 produced no code in 4,096 tokens. No successful rewrite rate is established. See `~/.local/state/cointos/q4-cache-edit-20261213/` for `task.txt`, `measure.py`, `checks.py` and the test logs.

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
base=root.parent/'q4-cache-edit-20261213'
rows=json.loads((base/'measured.json').read_text())
assert len(rows)==6 and all(r['match6']==1394 and r['new']==1402 for r in rows[:3])
for r in rows[3:]:
    log=(base/(r['name']+'.py.log')).read_text()
    assert 'Ran 11 tests' in log and 'FAILED (' in log
d=json.loads((base/'default-100.json').read_text())
assert d['usage']['completion_tokens']==4096 and not d['choices'][0]['message']['content']
```
