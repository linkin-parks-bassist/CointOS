"""Validate paired trials and report total edit distance, accuracy and handler latency."""
import json
import statistics
from pathlib import Path
from replay import distance, words

root = Path(__file__).resolve().parent
baseline = None
for label in ['before', 'after']:
    rows = [json.loads(line) for line in (root / f'{label}.jsonl').read_text().splitlines()]
    paired = [(r['name'], r['trial'], r['ref'], r['sha256']) for r in rows]
    if baseline is None:
        baseline = paired
    assert baseline == paired and len(set(paired)) == len(rows) == 96
    assert len({(r['name'], r['sha256'], r['text']) for r in rows}) == 32
    assert all(r['errors'] == distance(words(r['ref']), words(r['text'])) for r in rows)
    print(label)
    for group, select in [
        ('all', lambda r: True), ('originals', lambda r: r['name'].isdigit()),
        ('new', lambda r: r['name'].startswith('new')),
        ('singles', lambda r: r['name'].isdigit() or r['name'].startswith('new')),
        ('short <=5s speech', lambda r: r['seconds'] <= 5 and r['n']),
        *[(key, lambda r, key=key: r['name']==key) for key in ['0','1','2','3','joined','long','quiet','noise']]
    ]:
        subset = list(filter(select, rows))
        once = [r for r in subset if r['trial'] == 0]
        n = sum(r['n'] for r in once)
        e = sum(r['errors'] for r in once)
        times = sorted(r['ms'] for r in subset)
        first = sum(words(r['ref'])[:1] != words(r['text'])[:1] for r in once)
        print(group, len(once), f'{e}/{n}', round(100*(1-e/n), 2) if n else '-',
              'first mismatches', first, 'p50', round(statistics.median(times), 1),
              'p95', times[(95*len(times)-1)//100])

# Regression checks for the original loss, internal negation and false corrections.
results = {r['name']: words(r['text']) for r in rows}
assert results['2'][:2] == ['do', 'not']
assert 'do not turn off' in ' '.join(results['long'])
assert 'check' in results['joined']
assert 'cointos' in results['1'] and 'sherpa onnx' in ' '.join(results['1'])
assert all('cointos' not in results[name] for name in ['new20', 'new21'])
assert not results['quiet'] and not results['noise']
assert sum(r['errors'] for r in rows if not r['trial']) <= 11
