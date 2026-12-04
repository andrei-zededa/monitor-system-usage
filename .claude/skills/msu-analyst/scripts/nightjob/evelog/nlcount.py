#!/usr/bin/env python3
"""Count newlog entries matching a regex per time bucket. usage: nlcount.py <dir> <regex> <since ISO> [bucket: min|10min|hour|day] [--src a,b]"""
import sys, os, gzip, json, re, datetime as dt, collections
d, rx = sys.argv[1], re.compile(sys.argv[2])
since = dt.datetime.fromisoformat(sys.argv[3].replace('Z', '+00:00')).timestamp()
bucket = sys.argv[4] if len(sys.argv) > 4 and not sys.argv[4].startswith('--') else 'hour'
src = None
if '--src' in sys.argv: src = set(sys.argv[sys.argv.index('--src') + 1].split(','))
fmt = {'min': ('%m-%d %H:%M', 99), '10min': ('%m-%d %H:%M', 10), 'hour': ('%m-%d %H', 99), 'day': ('%m-%d', 99)}[bucket]
c = collections.Counter(); first = {}; 
for f in sorted(os.listdir(d)):
    if f.startswith('msu'): continue
    m = re.search(r'(\d{13})', f)
    if m and int(m.group(1)) / 1000 < since: continue
    op = gzip.open if f.endswith('.gz') else open
    try:
        with op(os.path.join(d, f), 'rt', errors='replace') as fh:
            for line in fh:
                if not rx.search(line): continue
                try: j = json.loads(line)
                except Exception: continue
                if src and j.get('source') not in src: continue
                ts = j.get('timestamp') or {}
                if not isinstance(ts, dict): continue
                t = int(ts.get('seconds', 0))
                if t < since: continue
                k = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime(fmt[0])[:fmt[1] + (5 if bucket == '10min' else 0)]
                c[k] += 1
    except Exception as ex:
        print(f"# error {f}: {ex}", file=sys.stderr)
for k in sorted(c): print(k + ('0' if bucket == '10min' else ''), c[k])
print(f"# total {sum(c.values())}")
