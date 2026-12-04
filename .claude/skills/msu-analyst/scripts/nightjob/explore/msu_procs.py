#!/usr/bin/env python3
"""CPU time and storage I/O per process group between two times (ps and /proc/*/io, every third interval).

    msu_procs.py <node.full.pkl> <fromISO> <toISO> [--labels resolved.json] [--top N]

Groups: Longhorn sync-agent per volume, replicas, engines, each VM, the ZFS kernel thread families, and
everything else by program name. --labels takes the resolved.json that run.py writes (volume labels).
ps TIME has 1 s resolution per process, so groups of many small threads are undercounted; a shell's I/O
figure includes the commands it has run and reaped.
"""
import json, os, sys
from collections import defaultdict
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from msulib import T, hms, load  # noqa: E402
from rep_data import make_group  # noqa: E402

a = sys.argv[1:]
if len(a) < 3:
    raise SystemExit(__doc__)
opt = {a[i]: a[i + 1] for i in range(3, len(a) - 1, 2)}
d = load(a[0]); t0, t1 = T(a[1]), T(a[2]); top = int(opt.get('--top', 28))
vols = json.load(open(opt['--labels'])).get('volumes', {}) if '--labels' in opt else {}
group = make_group(vols)


def pick(lst):
    ts = np.array([x[0] for x in lst])
    return lst[max(np.searchsorted(ts, t0, 'right') - 1, 0)], lst[min(np.searchsorted(ts, t1, 'left'), len(ts) - 1)]


pa, pb = pick(d['A']['ps']); ia, ib = pick(d['A']['procio'])
span = max(pb[0] - pa[0], 1); ncpu = sum(1 for k in d['B']['cpu'] if k.startswith('cpu') and k != 'cpu')
cpu = defaultdict(float); n = defaultdict(int); rss = defaultdict(float)
for pid, (r, t, c) in pb[1].items():
    g = group(c); n[g] += 1; rss[g] += r
    if pid in pa[1] and group(pa[1][pid][2]) == g and t >= pa[1][pid][1]:
        cpu[g] += t - pa[1][pid][1]
cmd_of = {pid: c for pid, (r, t, c) in pb[1].items()}
rd = defaultdict(float); wr = defaultdict(float)
for pid, v in ib[1].items():
    if pid in ia[1]:
        g = group(cmd_of.get(pid, '[' + v[7] + ']')); rd[g] += v[4] - ia[1][pid][4]; wr[g] += v[5] - ia[1][pid][5]
print(f'ps samples {hms(pa[0])} -> {hms(pb[0])} ({span:.0f} s); io samples {hms(ia[0])} -> {hms(ib[0])}')
print(f'CPU seen in ps deltas: {sum(cpu.values()) / span:.1f} CPUs of {ncpu}')
print(f"{'group':46} {'n':>4} {'CPUs':>6} {'rss GiB':>8}")
for g, v in sorted(cpu.items(), key=lambda kv: -kv[1])[:top]:
    print(f'{g:46} {n[g]:4d} {v / span:6.2f} {rss[g] / 1048576:8.2f}')
print(f"\n{'group':46} {'read GB':>8} {'write GB':>9}")
for g in sorted(set(rd) | set(wr), key=lambda g: -(rd[g] + wr[g]))[:top]:
    if rd[g] + wr[g] > 20e6:
        print(f'{g:46} {rd[g] / 1e9:8.2f} {wr[g] / 1e9:9.2f}')
