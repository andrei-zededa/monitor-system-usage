#!/usr/bin/env python3
"""Grep all newlog files in a dir for a regex; print time, source, msg (compact). usage: nlgrep.py <dir> <regex> [width] [--count-by-day]"""
import sys, os, gzip, json, re, datetime as dt, collections
d, rx = sys.argv[1], re.compile(sys.argv[2])
width = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else 300
byday = '--count-by-day' in sys.argv
out = []
for f in sorted(os.listdir(d)):
    if f.startswith('msu'):              # the msu capture lives in the same directory
        continue
    p = os.path.join(d, f)
    op = gzip.open if f.endswith('.gz') else open
    try:
        with op(p, 'rt', errors='replace') as fh:
            for line in fh:
                if not rx.search(line):
                    continue
                try:
                    j = json.loads(line)
                except Exception:
                    continue
                ts = j.get('timestamp') or {}
                if not isinstance(ts, dict): continue
                t = int(ts.get('seconds', 0)) + int(ts.get('nanos', 0)) / 1e9
                c = j.get('content', '')
                msg = c
                if c.startswith('{'):
                    try: msg = json.loads(c).get('msg', c)
                    except Exception: pass
                out.append((t, j.get('source', ''), msg.replace('\n', '\\n')))
    except Exception as ex:
        print(f"# error {f}: {ex}", file=sys.stderr)
out.sort()
if byday:
    c = collections.Counter(dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%Y-%m-%d %H:%M')[:15] + 'x' for t, _, _ in out)
    for k in sorted(c): print(k, c[k])
else:
    for t, s, m in out:
        print(f"{dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%m-%d %H:%M:%S')} [{s}] {m[:width]}")
print(f"# {len(out)} matches", file=sys.stderr)
