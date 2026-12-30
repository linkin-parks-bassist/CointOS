"""Count transcript edge deletion runs, not acoustic cutoffs."""
from pathlib import Path
import re
import sys


def edge(a, b):
    # End at bottom right; prefer exact matches, substitutions, deletion, insertion.
    d = [list(range(len(b)+1))] + [[i+1]+[0]*len(b) for i in range(len(a))]
    for i,x in enumerate(a,1):
        for j,y in enumerate(b,1):
            d[i][j] = min(d[i-1][j-1]+(x!=y),1+d[i-1][j],1+d[i][j-1])
    i,j=len(a),len(b)
    operations = ''
    while i or j:
        if i and j and d[i][j]==d[i-1][j-1]+(a[i-1]!=b[j-1]):
            operations = ('M' if a[i-1]==b[j-1] else 'S') + operations
            i-=1
            j-=1
        elif i and d[i][j]==1+d[i-1][j]:
            operations='D'+operations
            i-=1
        else:
            operations='I'+operations
            j-=1
    return len(operations)-len(operations.lstrip('D')), len(operations)-len(operations.rstrip('D'))


assert edge('a b c d e'.split(), ['c'])==(2,2)
assert edge(['a','b'],['a','x'])==(0,0)
for path in sys.argv[1:]:
    rows = []
    for line in Path(path).read_text().splitlines():
        if ' | [' not in line:
            continue
        idx, _, *columns = line.split('|')
        ref, raw, out = [re.findall('[a-z0-9]+', x.lower()) for x in columns]
        rows.append((int(idx),edge(ref,raw),edge(ref,out),len(ref), len(raw), len(out),raw==out, bool(ref)))
    for start in range(0,len(rows),12):
        group = [r for r in rows[start:start+12] if r[-1]]
        if not group:
            continue
        print(path,start,'n=',len(group),'identical transcripts',sum(r[-2] for r in group))
        print('at most half the reference length (raw, processed)',
              [r[0] for r in group if 2*r[4]<=r[3]], [r[0] for r in group if 2*r[5]<=r[3]])
        print('empty (raw, processed)', [r[0] for r in group if not r[4]], [r[0] for r in group if not r[5]])
        for length in [1,2]:
            print('edge >=',length,'raw, processed, newly affected, trailing (processed)',
                  [i for i,r,p,*_ in group if max(r)>=length],
                  [i for i,r,p,*_ in group if max(p)>=length],
                  [i for i,r,p,*_ in group if max(p)>=length>max(r)],
                  [i for i,r,p,*_ in group if p[1]>=length])
        print('clip: raw (leading,trailing) → processed',[(i,r,p) for i,r,p,*_ in group if max(*r,*p)])
