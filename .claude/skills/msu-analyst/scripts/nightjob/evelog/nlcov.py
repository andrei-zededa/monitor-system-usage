#!/usr/bin/env python3
"""Show time coverage of a flat newlog dir. usage: nlcov.py <persist-newlog-dir>..."""
import os,re,sys,datetime as dt
f=lambda t: dt.datetime.fromtimestamp(t,dt.timezone.utc).strftime('%Y-%m-%d %H:%M')
for d in sys.argv[1:]:
    ts=[]; n=0; sz=0
    for fn in os.listdir(d):
        if fn.startswith('msu'): continue
        n+=1
        try: sz+=os.path.getsize(os.path.join(d,fn))
        except OSError: pass
        m=re.search(r'(\d{13})',fn)
        if m: ts.append(int(m.group(1))/1000)
    ts.sort()
    gaps=[(f(a),f(b)) for a,b in zip(ts,ts[1:]) if b-a>4*3600]
    print(f"{d}: files={n} {sz/1e6:.1f}MB {f(ts[0])} .. {f(ts[-1])} gaps>4h: {gaps}")
