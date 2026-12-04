#!/usr/bin/env python3
"""Print the key per-interval metrics of one node between two times: the quickest way to see what a window
looks like before reading the report.

    msu_peek.py <node.full.pkl> <fromISO> <toISO> [--nvme DEV] [--zvol DEV]

Columns: CPU classes (% of all CPUs), busiest CPU, runnable/blocked tasks, load, I/O pressure, then MB/s,
IOPS, latency (ms per completed request) and utilisation for the first NVMe drive and the Longhorn zvol,
ZIL commits/s, ZFS write-throttle events, MemAvailable (GiB) and dirty page cache (MiB).
"""
import os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from msulib import T, hms, load, nvmes, busiest_zvol  # noqa: E402

a = sys.argv[1:]
if len(a) < 3:
    raise SystemExit(__doc__)
opt = {a[i]: a[i + 1] for i in range(3, len(a) - 1, 2)}
d = load(a[0]); t0, t1 = T(a[1]), T(a[2]); B = d['B']
nv = opt.get('--nvme') or (nvmes(d) or [None])[0]; zd = opt.get('--zvol') or busiest_zvol(d)
c = B['cpu']; ts = c['ts']; dv = np.diff(c['cpu'], axis=0); tot = dv[:, :8].sum(axis=1)
ncpu = sum(1 for k in c if k.startswith('cpu') and k not in ('cpu',))
pc = np.stack([np.diff(c['cpu%d' % i], axis=0) for i in range(ncpu)])
pct = np.maximum(pc[:, :, :8].sum(axis=2), 1)
pc_busy = 100 * (1 - (pc[:, :, 3] + pc[:, :, 4]) / pct); pc_iow = 100 * pc[:, :, 4] / pct


def on(s, v):
    """Counter-derived series aligned to the CPU sample times."""
    return np.interp(ts[1:], s['ts'][1:], v)


def drate(dev, col, k=1.0):
    x = B['disk'][dev]; return on(x, np.diff(x['v'][:, col]) / np.diff(x['ts']) * k)


def dlat(dev, ms, ios):
    x = B['disk'][dev]; a_ = np.diff(x['v'][:, ms]); b_ = np.diff(x['v'][:, ios]); return on(x, np.where(b_ > 0, a_ / np.maximum(b_, 1), 0))


cols = [('busy%', 100 * (1 - (dv[:, 3] + dv[:, 4]) / tot)), ('usr', 100 * (dv[:, 0] + dv[:, 1]) / tot), ('sys', 100 * dv[:, 2] / tot), ('iow', 100 * dv[:, 4] / tot),
        ('maxcpu', pc_busy.max(axis=0)), ('maxiow', pc_iow.max(axis=0)), ('run', B['stat']['procs_running'][1:]), ('blk', B['stat']['procs_blocked'][1:]), ('load1', B['loadavg']['l1'][1:])]
if 'psi_io' in B:
    p = B['psi_io']; cols += [('ioSome', on(p, np.diff(p['some_total']) / np.diff(p['ts']) / 1e4)), ('ioFull', on(p, np.diff(p['full_total']) / np.diff(p['ts']) / 1e4))]
for name, dev in (('nv', nv), ('zd', zd)):
    if dev and dev in B['disk']:
        cols += [(name + 'wMB', drate(dev, 6, 512 / 1e6)), (name + 'w/s', drate(dev, 4)), (name + 'wLat', dlat(dev, 7, 4)), (name + 'rMB', drate(dev, 2, 512 / 1e6)),
                 (name + 'rLat', dlat(dev, 3, 0)), (name + 'ut%', drate(dev, 9, 0.1))]
z = B['zfs_zil']; cols.append(('zil/s', on(z, np.diff(z['zil_commit_count']) / np.diff(z['ts']))))
dm = B['zfs_dmu_tx']; cols.append(('thrott', on(dm, sum(np.diff(dm[k]) for k in dm if k.startswith('dmu_tx_') and ('delay' in k or 'throttle' in k)))))
mi = B['meminfo']; cols += [('availG', np.interp(ts[1:], mi['ts'], mi['MemAvailable']) / 1048576), ('dirtyM', np.interp(ts[1:], mi['ts'], mi['Dirty']) / 1024)]
print(f'{ncpu} CPUs; nv = {nv}; zd = {zd}; {len(ts)} samples')
print('time     dt   ' + ' '.join(f'{n:>7}' for n, _ in cols))
for k in np.nonzero((ts[1:] >= t0) & (ts[1:] <= t1))[0]:
    print(f"{hms(ts[k + 1])} {ts[k + 1] - ts[k]:4.1f} " + ' '.join(f'{v[k]:7.1f}' if abs(v[k]) < 1e5 else f'{v[k]:7.0f}' for _, v in cols))
