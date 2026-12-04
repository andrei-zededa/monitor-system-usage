#!/usr/bin/env python3
"""ZFS view of a window against a baseline window, for one node.

    msu_zfs.py <node.full.pkl> <fromISO> <toISO> <baselineFromISO> <baselineToISO>

Prints: every transaction group in the window (dirty and written bytes, time open, quiesce/wait/sync times),
the pool latency histogram deltas (zpool iostat -w) as percentiles for both windows, the sampled queue depths
(zpool iostat -q), ZIL and dmu_tx (write throttle) deltas, ARC size, and per-dataset written/read bytes.
"""
import datetime as dt, os, pickle, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from msulib import nvmes, pool as pool_name  # noqa: E402
if len(sys.argv) < 6:
    raise SystemExit(__doc__)
import numpy as np
d = pickle.load(open(sys.argv[1], 'rb')); A, B = d['A'], d['B']
POOL = pool_name(d); NV = nvmes(d)
T = lambda s: dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc).timestamp()
t0, t1, b0, b1 = (T(x) for x in sys.argv[2:6])
hms = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%H:%M:%S')
# --- txgs: birth is ns since boot (hrtime); map to wall clock via first_seen of the open txg
tx = A['txgs']; fs = A['txgs_first_seen']
ids = sorted(tx)
# estimate offset: for txgs first seen while Open, birth <= first_seen; use min over (first_seen - birth/1e9)
off = min(fs[i] - tx[i][1][0] / 1e9 for i in ids)
rows = []
for i in ids:
    st, r = tx[i]
    birth = r[0] / 1e9 + off
    rows.append((i, birth, st, r[1], r[2], r[3], r[4], r[5], r[6] / 1e9, r[7] / 1e6, r[8] / 1e6, r[9] / 1e6))
R = np.array([[x[0], x[1], x[3], x[4], x[5], x[6], x[7], x[8], x[9], x[10], x[11]] for x in rows if x[2] == 'C'])
print(f"txgs committed in capture: {len(R)}; wall-clock offset est. {off:.1f}")
def stat(m, name):
    r = R[m]
    if not len(r): print(name, 'none'); return
    print(f"{name}: n={len(r)} dirty MB p50={np.median(r[:,2])/1e6:.0f} max={r[:,2].max()/1e6:.0f} | written MB p50={np.median(r[:,4])/1e6:.0f} max={r[:,4].max()/1e6:.0f} sum={r[:,4].sum()/1e9:.1f} GB | sync ms p50={np.median(r[:,10]):.0f} p95={np.percentile(r[:,10],95):.0f} max={r[:,10].max():.0f} | open s p50={np.median(r[:,7]):.2f} min={r[:,7].min():.2f} max={r[:,7].max():.2f} | wait ms max={r[:,9].max():.1f} quiesce ms max={r[:,8].max():.2f}")
stat((R[:, 1] >= b0) & (R[:, 1] < b1), 'baseline txgs')
stat((R[:, 1] >= t0) & (R[:, 1] < t1), 'window txgs  ')
print('txg       birth     dirtyMB  readMB  writtenMB  reads writes  open_s  quiesce_ms wait_ms sync_ms')
for r in R[(R[:, 1] >= t0 - 6) & (R[:, 1] < t1)]:
    print(f"{int(r[0])}  {hms(r[1])} {r[2]/1e6:9.0f} {r[3]/1e6:7.0f} {r[4]/1e6:10.0f} {int(r[5]):6d} {int(r[6]):6d} {r[7]:7.2f} {r[8]:10.3f} {r[9]:7.2f} {r[10]:7.0f}")
# --- latency histograms
zh = A['zhist']; hts = np.array([x[0] for x in zh]); labels = zh[0][2]
cols = ['tot_r', 'tot_w', 'disk_r', 'disk_w', 'syncq_r', 'syncq_w', 'asyncq_r', 'asyncq_w', 'scrub', 'trim', 'rebuild']
def lab2ns(l):
    u = {'ns': 1, 'us': 1e3, 'ms': 1e6, 's': 1e9}
    for k in ('ns', 'us', 'ms', 's'):
        if l.endswith(k): return float(l[:-len(k)]) * u[k]
ub = np.array([lab2ns(l) for l in labels])
def hdelta(ta, tb):
    i0 = max(np.searchsorted(hts, ta, 'right') - 1, 0); i1 = min(np.searchsorted(hts, tb, 'left'), len(hts) - 1)
    return zh[i1][1] - zh[i0][1], hts[i0], hts[i1]
def pct(h, q):
    c = np.cumsum(h); 
    if c[-1] == 0: return float('nan')
    return ub[np.searchsorted(c, q * c[-1])]
def fmt(ns):
    if ns != ns: return '   -'
    return f"{ns/1e3:.0f}us" if ns < 1e6 else (f"{ns/1e6:.0f}ms" if ns < 1e9 else f"{ns/1e9:.0f}s")
for name, (ta, tb) in (('baseline', (b0, b1)), ('window', (t0, t1))):
    h, a, b = hdelta(ta, tb)
    print(f"\nlatency histogram deltas {name} {hms(a)}->{hms(b)} (upper bucket bounds)")
    print(f"{'':10} {'count':>12} {'p50':>7} {'p90':>7} {'p99':>7} {'p99.9':>7} {'max':>7}   >=16ms  >=134ms  >=1s")
    for j, cn in enumerate(cols[:8]):
        hc = h[:, j]; nz = np.nonzero(hc)[0]
        mx = ub[nz[-1]] if len(nz) else float('nan')
        print(f"{cn:10} {hc.sum():12d} {fmt(pct(hc,.5)):>7} {fmt(pct(hc,.9)):>7} {fmt(pct(hc,.99)):>7} {fmt(pct(hc,.999)):>7} {fmt(mx):>7} {hc[ub>=16e6].sum():8d} {hc[ub>=134e6].sum():8d} {hc[ub>=1e9].sum():5d}")
# --- queue depth samples + vdev since-boot stats
print('\nzpool iostat -q instantaneous queues (pool row) at A samples in window: time syncq_r(p/a) syncq_w(p/a) asyncq_r(p/a) asyncq_w(p/a) | per NVMe: asyncq_w p/a')
ZC = ["alloc","free","ops_r","ops_w","bw_r","bw_w","total_wait_r","total_wait_w","disk_wait_r","disk_wait_w","syncq_wait_r","syncq_wait_w","asyncq_wait_r","asyncq_wait_w","scrub_wait","trim_wait","rebuild_wait","syncq_r_pend","syncq_r_activ","syncq_w_pend","syncq_w_activ","asyncq_r_pend","asyncq_r_activ","asyncq_w_pend","asyncq_w_activ","scrubq_pend","scrubq_activ","trimq_pend","trimq_activ","rebuildq_pend","rebuildq_activ"]
ix = {k: i for i, k in enumerate(ZC)}
mxb = {k: 0 for k in ('syncq_w_pend', 'asyncq_w_pend', 'asyncq_w_activ', 'syncq_r_pend', 'asyncq_r_pend')}
for ts, rows, err in A['ziostat']:
    if POOL not in rows: continue
    p = rows[POOL]
    if b0 <= ts < b1:
        for k in mxb: mxb[k] = max(mxb[k], p[ix[k]])
    if t0 - 35 <= ts <= t1 + 35:
        q = lambda r, a: f"{r[ix[a+'_pend']]}/{r[ix[a+'_activ']]}"
        print(f"  {hms(ts)} {q(p,'syncq_r'):>7} {q(p,'syncq_w'):>7} {q(p,'asyncq_r'):>7} {q(p,'asyncq_w'):>9} | " + ' '.join(f"{q(rows[x],'asyncq_w'):>7}" for x in NV if x in rows) + f"   alloc={p[0]/1e12:.3f}T err={err}")
print('  baseline max of sampled queues:', mxb, ' samples with err:', sum(1 for x in A['ziostat'] if x[2]))
# --- ZIL / throttle / ARC
def rr(s, k, ta, tb):
    m = (s['ts'] >= ta) & (s['ts'] <= tb); v = s[k][m]; t = s['ts'][m]
    return (v[-1] - v[0]), (t[-1] - t[0])
for name, (ta, tb) in (('baseline', (b0, b1)), ('window', (t0, t1))):
    z = B['zfs_zil']; dm = B['zfs_dmu_tx']; io = B['zfs_%s_iostats' % POOL]; arc = B['zfs_arcstats']
    c, s = rr(z, 'zil_commit_count', ta, tb); bn, _ = rr(z, 'zil_itx_metaslab_normal_bytes', ta, tb); bw, _ = rr(z, 'zil_itx_metaslab_normal_write', ta, tb)
    aw, _ = rr(io, 'arc_write_bytes', ta, tb); ar, _ = rr(io, 'arc_read_bytes', ta, tb)
    m = (arc['ts'] >= ta) & (arc['ts'] <= tb)
    print(f"\n{name} ({s:.0f} s): zil commits/s {c/s:.1f}, zil bytes {bn/1e9:.2f} GB (on-disk {bw/1e9:.2f} GB), pool arc_write {aw/1e9:.2f} GB, arc_read {ar/1e9:.2f} GB")
    print('   dmu_tx deltas:', {k: int(rr(dm, k, ta, tb)[0]) for k in dm if k != 'ts' and rr(dm, k, ta, tb)[0] and k != 'dmu_tx_assigned'}, ' assigned/s', round(rr(dm, 'dmu_tx_assigned', ta, tb)[0] / s))
    print(f"   ARC size GiB min/max {arc['size'][m].min()/2**30:.2f}/{arc['size'][m].max()/2**30:.2f}, c {arc['c'][m].min()/2**30:.2f}/{arc['c'][m].max()/2**30:.2f}, c_max {arc['c_max'][m].max()/2**30:.2f}, hits {int(rr(arc,'hits',ta,tb)[0])}, misses {int(rr(arc,'misses',ta,tb)[0])}, memory_throttle_count {int(rr(arc,'memory_throttle_count',ta,tb)[0])}, dnode/meta: {arc.get('arc_meta_used', arc['size'])[m].max()/2**30:.2f}")
print('\nobjsets:')
for name, o in B['objset'].items():
    for wn, (ta, tb) in (('base', (b0, b1)), ('win', (t0, t1))):
        w, s = rr(o, 'nwritten', ta, tb); r, _ = rr(o, 'nread', ta, tb); ws, _ = rr(o, 'writes', ta, tb)
        print(f"  {o['dataset']:22} {wn:5} written {w/1e9:8.2f} GB ({w/s/1e6:7.1f} MB/s) read {r/1e9:8.2f} GB writes/s {ws/s:8.0f}")
print('\nzpool status rows (last in window):', [x for x in A['zstatus'] if x[0] <= t1][-1][1:], ' distinct states in capture:', {str(x[1]) for x in A['zstatus']} .__len__())
