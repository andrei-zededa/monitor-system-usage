#!/usr/bin/env python3
"""Everything else for one node, window against baseline: SMART counters over the whole capture, every block
device (throughput, latency, utilisation, queue), network interface errors, cgroup CPU throttling and the
QEMU processes.

    msu_misc.py <node.full.pkl> <node.lite.pkl> <fromISO> <toISO> <baselineFromISO> <baselineToISO>
"""
import datetime as dt, pickle, re, sys
import numpy as np
if len(sys.argv) < 7:
    raise SystemExit(__doc__)
import numpy as np
d = pickle.load(open(sys.argv[1], 'rb')); L = pickle.load(open(sys.argv[2], 'rb')); A, B = d['A'], d['B']
T = lambda s: dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc).timestamp()
t0, t1, b0, b1 = (T(x) for x in sys.argv[3:7])
hms = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%d %H:%M:%S')
print('--- SMART (whole capture, lite)')
for dev, lst in sorted(L['A']['smart'].items()):
    first, last = lst[0], lst[-1]
    print(f" {dev}: {len(lst)} samples {hms(first[0])} -> {hms(last[0])}; errs flagged {sum(1 for x in lst if x[2])}; model {last[1].get('Model Number')} fw {last[1].get('Firmware Version')} sn {last[1].get('Serial Number')} health {last[1].get('health')} errlog {last[1].get('error_log')}")
    keys = [k for k in last[1] if isinstance(last[1][k], int)]
    for k in keys:
        vals = [x[1].get(k) for x in lst if k in x[1]]
        if not vals: continue
        ch = vals[-1] - vals[0]
        j = [x for x in lst if t0 <= x[0] <= t1 + 30 and k in x[1]]
        jd = (j[-1][1][k] - j[0][1][k]) if len(j) > 1 else 0
        print(f"    {k:38} first {vals[0]:>16,} last {vals[-1]:>16,} delta {ch:>12,}  min {min(vals):,} max {max(vals):,}  job-window delta {jd:,}")
print('\n--- disk devices: window vs baseline (await ms = time per completed I/O)')
def dstat(dev, ta, tb):
    x = B['disk'][dev]; m = (x['ts'] >= ta) & (x['ts'] <= tb); v = x['v'][m]; t = x['ts'][m]
    if len(t) < 2: return None
    dv = v[-1] - v[0]; s = t[-1] - t[0]
    per = np.diff(v, axis=0); pt = np.diff(t)
    wa = np.where(per[:, 4] > 0, per[:, 7] / np.maximum(per[:, 4], 1), 0); ra = np.where(per[:, 0] > 0, per[:, 3] / np.maximum(per[:, 0], 1), 0)
    return dict(r_iops=dv[0] / s, w_iops=dv[4] / s, r_mb=dv[2] * 512 / 1e6 / s, w_mb=dv[6] * 512 / 1e6 / s, r_aw=dv[3] / max(dv[0], 1), w_aw=dv[7] / max(dv[4], 1),
                util=dv[9] / 10 / s, aqu=dv[10] / 1000 / s, w_aw_max=wa.max(), r_aw_max=ra.max(), util_max=(per[:, 9] / 10 / pt).max(), infl_max=v[:, 8].max(),
                fl=dv[15] / s, fl_aw=dv[16] / max(dv[15], 1), w_mb_max=(per[:, 6] * 512 / 1e6 / pt).max(), r_mb_max=(per[:, 2] * 512 / 1e6 / pt).max(), d_mb=dv[13] * 512 / 1e6 / s)
print(f"{'dev':8} {'':4} {'r/s':>8} {'w/s':>8} {'rMB/s':>7} {'wMB/s':>7} {'wMBmax':>7} {'r_await':>7} {'w_await':>7} {'w_aw max':>8} {'r_aw max':>8} {'aqu-sz':>6} {'util%':>6} {'utilmax':>7} {'inflmax':>7} {'flush/s':>7} {'fl_aw':>6}")
for dev in sorted(B['disk'], key=lambda s: (s[:2], len(s), s)):
    for nm, (ta, tb) in (('base', (b0, b1)), ('job', (t0, t1))):
        s = dstat(dev, ta, tb)
        if not s or (s['r_iops'] + s['w_iops'] < 0.05 and nm == 'base'): break
        print(f"{dev:8} {nm:4} {s['r_iops']:8.1f} {s['w_iops']:8.1f} {s['r_mb']:7.1f} {s['w_mb']:7.1f} {s['w_mb_max']:7.1f} {s['r_aw']:7.2f} {s['w_aw']:7.2f} {s['w_aw_max']:8.2f} {s['r_aw_max']:8.2f} {s['aqu']:6.2f} {s['util']:6.1f} {s['util_max']:7.1f} {s['infl_max']:7.0f} {s['fl']:7.1f} {s['fl_aw']:6.2f}")
print('\n--- network interfaces with most traffic in window (MB/s rx/tx, errs, drops deltas)')
nd = A['netdev']; nts = np.array([x[0] for x in nd])
def nwin(ta, tb):
    i0 = max(np.searchsorted(nts, ta, 'right') - 1, 0); i1 = min(np.searchsorted(nts, tb, 'left'), len(nts) - 1); return nd[i0], nd[i1]
for nm, (ta, tb) in (('base', (b0, b1)), ('job', (t0, t1))):
    a, b = nwin(ta, tb); s = b[0] - a[0]; rows = []
    for dev, v in b[1].items():
        if dev in a[1]:
            w = a[1][dev]; rows.append(((v[0] - w[0] + v[4] - w[4]) / s, dev, (v[0] - w[0]) / s / 1e6, (v[4] - w[4]) / s / 1e6, v[2] - w[2], v[3] - w[3], v[6] - w[6], v[7] - w[7]))
    rows.sort(reverse=True)
    print(f" {nm} {hms(a[0])}->{hms(b[0])}: " + '; '.join(f"{r[1]} rx {r[2]:.1f} tx {r[3]:.1f} MB/s rxerr {r[4]} rxdrop {r[5]} txerr {r[6]} txdrop {r[7]}" for r in rows[:6]))
    print('    any errs/drops:', [(r[1], r[4], r[5], r[6], r[7]) for r in rows if r[4] or r[5] or r[6] or r[7]][:12])
print('\n--- cgroup cpu throttling deltas')
for nm, (ta, tb) in (('base', (b0, b1)), ('job', (t0, t1))):
    rows = []
    for path, s in B['cgcpu'].items():
        m = (s['ts'] >= ta) & (s['ts'] <= tb)
        if m.sum() < 2 or 'nr_throttled' not in s: continue
        dn = s['nr_throttled'][m][-1] - s['nr_throttled'][m][0]; dp = s['nr_periods'][m][-1] - s['nr_periods'][m][0]; dtt = s['throttled_time'][m][-1] - s['throttled_time'][m][0]
        if dn > 0: rows.append((dtt / 1e9, dn, dp, path))
    rows.sort(reverse=True)
    print(f" {nm}: cgroups with throttling: {len(rows)} of {len(B['cgcpu'])}")
    for r in rows[:8]: print(f"    throttled {r[0]:8.2f} s in {int(r[1])}/{int(r[2])} periods  {r[3][-110:]}")
print('\n--- QEMU processes: CPU cores (user+sys), guest share, run-queue wait ms/s, in window vs baseline')
for key, s in sorted(B['pid'].items()):
    pid, kind = key.split('/')
    if kind != 'stat' or not str(B['pidcomm'].get(int(pid), '')).startswith(('qemu-kvm', 'qemu-system')): continue
    out = []
    for nm, (ta, tb) in (('base', (b0, b1)), ('job', (t0, t1))):
        m = (s['ts'] >= ta) & (s['ts'] <= tb)
        if m.sum() < 2: continue
        sp = s['ts'][m][-1] - s['ts'][m][0]
        cpu = ((s['utime'] + s['stime'])[m][-1] - (s['utime'] + s['stime'])[m][0]) / 100 / sp
        gst = (s['guest_time'][m][-1] - s['guest_time'][m][0]) / 100 / sp
        blk = (s['blkio_ticks'][m][-1] - s['blkio_ticks'][m][0]) / 100 / sp
        ss = B['pid'].get(pid + '/schedstat'); w = float('nan')
        if ss is not None:
            mm = (ss['ts'] >= ta) & (ss['ts'] <= tb); w = (ss['wait_ns'][mm][-1] - ss['wait_ns'][mm][0]) / 1e6 / sp
        per = np.diff((s['utime'] + s['stime'])[m]) / 100 / np.diff(s['ts'][m])
        out.append(f"{nm}: cores {cpu:5.2f} (max {per.max():5.2f}) guest {gst:5.2f} blkio-delay {blk:5.3f} s/s main-thread runq wait {w:7.2f} ms/s rss {s['rss_pages'][m][-1]*4096/2**30:5.1f}G threads {int(s['threads'][m][-1])}")
    print(f" pid {pid:>6}: " + ' | '.join(out))
