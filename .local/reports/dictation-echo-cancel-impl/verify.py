"""Recompute each transcript score from the saved evidence with a full edit matrix."""
import ast
from pathlib import Path
import re
import sys


def edits(a, b):
    matrix = [list(range(len(b)+1))] + [[i+1]+[0]*len(b) for i in range(len(a))]
    for i, x in enumerate(a,1):
        for j, y in enumerate(b,1):
            matrix[i][j] = min(1+matrix[i][j-1], 1+matrix[i-1][j], matrix[i-1][j-1]+int(x!=y))
    return matrix[-1][-1]


for path in sys.argv[1:]:
    scores = []
    for line in Path(path).read_text().splitlines():
        if ' | [' not in line:
            continue
        idx, counts, *columns = [part.strip() for part in line.split('|')]
        assert int(idx)==len(scores)
        text, raw, filtered = [re.findall('[a-z0-9]+', x.lower()) for x in columns]
        row = [len(text), edits(text, raw), edits(text, filtered)]
        assert row == ast.literal_eval(counts)
        scores.append(row)
    assert len(scores) in (12,24)
    for start in range(0,len(scores),12):
        n, a, b = map(sum,zip(*scores[start:start+12]))
        print(path, start, n, a, b, '%.1f%% → %.1f%%'%(a*100/n,b*100/n) if n else 'insertions')
