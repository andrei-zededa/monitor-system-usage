#!/usr/bin/env python3
"""Group kernel newlog entries (severity err/warn/crit or matching --grep) by normalized text. usage: nlkern.py <dir> <sinceISO> [--grep RE] [--top N]"""
import sys, os, gzip, json, re, datetime as dt, collections
d = sys.argv[1]; since = dt.datetime.fromisoformat(sys.argv[2].replace('Z', '+00:00')).timestamp()
g = re.compile(sys.argv[sys.argv.index('--grep') + 1]) if '--grep' in sys.argv else None
top = int(sys.argv[sys.argv.index('--top') + 1]) if '--top' in sys.argv else 40
c = collections.Counter(); first = {}; last = {}
norm = lambda s: re.sub(r'0x[0-9a-f]+|\b[0-9a-f]{8,}\b|\d+', 'N', s.split('\n')[0])[:150]
f2 = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%m-%d %H:%M')
for f in sorted(os.listdir(d)):
    if f.startswith('msu'): continue
    m = re.search(r'(\d{13})', f)
    if m and int(m.group(1)) / 1000 < since: continue
    op = gzip.open if f.endswith('.gz') else open
    try:
        with op(os.path.join(d, f), 'rt', errors='replace') as fh:
            for line in fh:
                if '"kernel"' not in line: continue
                try: j = json.loads(line)
                except Exception: continue
                if j.get('source') != 'kernel': continue
                t = int((j.get('timestamp') or {}).get('seconds', 0))
                if t < since: continue
                sev = j.get('severity', ''); msg = j.get('content', '')
                if g:
                    if not g.search(msg): continue
                elif sev not in ('err', 'error', 'crit', 'alert', 'emerg', 'warn', 'warning'): continue
                k = (sev, norm(msg)); c[k] += 1; first.setdefault(k, t); last[k] = t
    except Exception as ex: print(f"# error {f}: {ex}", file=sys.stderr)
for k, v in c.most_common(top): print(f"{v:6d} {f2(first[k])}..{f2(last[k])} [{k[0]}] {k[1]}")
print(f"# {sum(c.values())} entries, {len(c)} distinct")
