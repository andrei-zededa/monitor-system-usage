#!/usr/bin/env python3
"""Print EVE newlog entries in a UTC time window, compactly.
usage: nl.py <newlog-dir> <startISO> <endISO> [--src a,b] [--xsrc a,b] [--grep RE] [--xgrep RE] [--max N] [--width W]
"""
import sys, os, gzip, json, re, datetime as dt

def parse_iso(s):
    return dt.datetime.fromisoformat(s.replace('Z', '+00:00')).replace(tzinfo=dt.timezone.utc).timestamp()

def main():
    a = sys.argv[1:]
    d, s, e = a[0], parse_iso(a[1]), parse_iso(a[2])
    opt = {'--src': None, '--xsrc': None, '--grep': None, '--xgrep': None, '--max': '100000', '--width': '400'}
    i = 3
    while i < len(a):
        opt[a[i]] = a[i + 1]; i += 2
    src = set(opt['--src'].split(',')) if opt['--src'] else None
    xsrc = set(opt['--xsrc'].split(',')) if opt['--xsrc'] else set()
    g = re.compile(opt['--grep']) if opt['--grep'] else None
    xg = re.compile(opt['--xgrep']) if opt['--xgrep'] else None
    mx = int(opt['--max']); w = int(opt['--width'])
    files = []
    for f in sorted(os.listdir(d)):
        if f.startswith('msu'):          # the msu capture lives in the same directory
            continue
        m = re.search(r'(\d{13})', f)
        if not m:
            files.append((float('inf'), f)); continue
        files.append((int(m.group(1)) / 1000.0, f))
    files.sort()
    # file timestamp = end of file; include files whose end >= s and whose previous end <= e
    sel = []
    prev = 0
    for t, f in files:
        if t >= s and prev <= e:
            sel.append(f)
        prev = t if t != float('inf') else prev
    out = []
    for f in sel:
        p = os.path.join(d, f)
        op = gzip.open if f.endswith('.gz') else open
        try:
            with op(p, 'rt', errors='replace') as fh:
                for line in fh:
                    line = line.strip()
                    if not line.startswith('{'):
                        continue
                    try:
                        j = json.loads(line)
                    except Exception:
                        continue
                    ts = j.get('timestamp') or {}
                    if not isinstance(ts, dict) or 'seconds' not in ts:
                        continue
                    t = int(ts.get('seconds', 0)) + int(ts.get('nanos', 0)) / 1e9
                    if t < s or t > e:
                        continue
                    so = j.get('source', '')
                    if src and so not in src: continue
                    if so in xsrc: continue
                    c = j.get('content', '')
                    msg = c
                    if c.startswith('{'):
                        try:
                            cj = json.loads(c)
                            msg = cj.get('msg', c)
                            extra = {k: v for k, v in cj.items() if k not in ('msg', 'file', 'func', 'level', 'pid', 'source', 'time')}
                            if extra:
                                msg += ' ' + json.dumps(extra, sort_keys=True)
                        except Exception:
                            pass
                    full = f"{so} {j.get('severity','')} {msg}"
                    if g and not g.search(full): continue
                    if xg and xg.search(full): continue
                    out.append((t, so, j.get('severity', ''), msg.replace('\n', '\\n')))
        except Exception as ex:
            print(f"# error reading {f}: {ex}", file=sys.stderr)
    out.sort(key=lambda x: x[0])
    for t, so, sev, msg in out[:mx]:
        print(f"{dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%m-%d %H:%M:%S.%f')[:-3]} [{so}] {sev[:4]} {msg[:w]}")
    if len(out) > mx:
        print(f"# ... {len(out) - mx} more lines truncated")
    print(f"# {len(out)} lines from {len(sel)} files", file=sys.stderr)

main()
