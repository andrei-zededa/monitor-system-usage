#!/usr/bin/env python3
"""Per-night snapshot freeze time per volume: first 'Starting to snapshot: <replica> <snap>' to last
'Finished to snapshot: <replica> <snap>' in the engine log, with the per-replica share.
usage: snaplock.py <instance-manager log>... [--since YYYY-MM-DD] [--names pvc-xxxxxxxx=label,...] [--min S] [--ipnames ip=label,...]

The volume printed is the first group of the PVC name (pvc-xxxxxxxx); --ipnames maps the instance-manager pod
IPs to node names, so that the per-replica share reads as 'node-a 0.1, node-b 23.8'."""
import sys, re, collections, datetime as dt
args = sys.argv[1:]; since = '0'; names = {}; ipn = {}; mins = 5.0; files = []
i = 0
while i < len(args):
    if args[i] == '--since': since = args[i+1]; i += 2
    elif args[i] == '--min': mins = float(args[i+1]); i += 2
    elif args[i] in ('--names', '--ipnames'):
        d = names if args[i] == '--names' else ipn
        for kv in args[i+1].split(','):
            k, v = kv.split('='); d[k] = v
        i += 2
    else: files.append(args[i]); i += 1
tag_re = re.compile(r'\[(pvc-[0-9a-f]{8})-[0-9a-f-]{27}-e-\d+\]')
ev_re = re.compile(r'msg="(Starting|Finished) to snapshot: ([0-9.]+):(\d+) (\S+) UserCreated (true|false)')
ts = lambda s: dt.datetime.strptime(s[:26].rstrip('Z'), '%Y-%m-%dT%H:%M:%S.%f')
snaps = collections.defaultdict(lambda: {'s': {}, 'f': {}, 'user': None})
votes = collections.defaultdict(collections.Counter)
tmo = collections.defaultdict(list)
for f in files:
    with open(f, errors='replace') as fh:
        for line in fh:
            if line[:10] < since: continue
            m = ev_re.search(line)
            if m:
                kind, ip, port, name, user = m.groups()
                t = ts(line); s = snaps[name]; s['user'] = user
                s['s' if kind == 'Starting' else 'f'][(ip, port)] = t
                tg = tag_re.search(line)
                if tg: votes[(ip, port)][tg.group(1)] += 1
            elif 'R/W Timeout. No response received' in line:
                tg = tag_re.search(line)
                if tg: tmo[line[:10]].append(f"{names.get(tg.group(1), tg.group(1))}@{line[11:19]}")
vol_of = {a: c.most_common(1)[0][0] for a, c in votes.items()}
nights = collections.defaultdict(list)
for name, s in snaps.items():
    if not s['s'] or not s['f']: continue
    t0 = min(s['s'].values()); t1 = max(s['f'].values())
    vols = collections.Counter(vol_of.get(a) for a in list(s['s']) + list(s['f']) if vol_of.get(a))
    vol = vols.most_common(1)[0][0] if vols else '?'
    per = {ipn.get(a[0], a[0]): (s['f'][a] - s['s'][a]).total_seconds() for a in s['f'] if a in s['s']}
    nights[t0.strftime('%Y-%m-%d')].append(((t1 - t0).total_seconds(), vol, t0, per, s['user']))
print(f"{'night':10s} {'n':>3s} {'max s':>6s}  freezes >= {mins:g} s  (volume: total s @start [per-replica s])  || R/W timeouts")
for n in sorted(set(nights) | set(tmo)):
    l = sorted(nights.get(n, []), key=lambda r: -r[0])
    slow = '; '.join(f"{names.get(v, v)}{'' if u == 'true' else '(sys)'}: {d:.1f}@{t0.strftime('%H:%M:%S')} [{', '.join(f'{k} {x:.1f}' for k, x in sorted(per.items()))}]" for d, v, t0, per, u in l if d >= mins)
    print(f"{n} {len(l):3d} {l[0][0] if l else 0:6.1f}  {slow or '-'}  || {' '.join(tmo.get(n, [])) or '-'}")
