#!/usr/bin/env python3
"""Whole-capture overview of one node in time buckets: where are the busy periods?

    msu_overview.py <node.lite.pkl | node.full.pkl> [bucket seconds, default 1800]

Per bucket: CPU busy and system % (mean, max), write/read MB/s of the first NVMe drive and of the Longhorn
zvol (mean, max), zvol utilisation (max) and I/O pressure "full" (max). Rows marked <== stand out.
"""
import datetime as dt, os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from msulib import load, nvmes, busiest_zvol  # noqa: E402

if len(sys.argv) < 2:
    raise SystemExit(__doc__)
d = load(sys.argv[1]); B = d['B']; bs = int(sys.argv[2]) if len(sys.argv) > 2 else 1800
hm = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%d %H:%M')
nv = (nvmes(d) or [None])[0]; zd = busiest_zvol(d)
c = B['cpu']; ts = c['ts']; dv = np.diff(c['cpu'], axis=0); tot = dv[:, :8].sum(axis=1); gaps = np.diff(ts)
busy = 100 * (1 - (dv[:, 3] + dv[:, 4]) / tot); sysp = 100 * dv[:, 2] / tot


def dr(dev, col, k):
    if not dev or dev not in B['disk']:
        return np.zeros(len(ts) - 1)
    x = B['disk'][dev]; return np.interp(ts[1:], x['ts'][1:], np.diff(x['v'][:, col]) / np.diff(x['ts']) * k)


nvw, nvr, zdw, zdr, zdu = dr(nv, 6, 512 / 1e6), dr(nv, 2, 512 / 1e6), dr(zd, 6, 512 / 1e6), dr(zd, 2, 512 / 1e6), dr(zd, 9, 0.1)
if 'psi_io' in B:
    p = B['psi_io']; ios = np.interp(ts[1:], p['ts'][1:], np.diff(p['full_total']) / np.diff(p['ts']) / 1e4)
else:
    ios = np.zeros(len(ts) - 1)
print(f'{len(ts)} samples {hm(ts[0])} -> {hm(ts[-1])}; gaps over 15 s: {[(hm(ts[i]), round(float(gaps[i]), 1)) for i in np.nonzero(gaps > 15)[0]][:20]}; nvme {nv}, zvol {zd}')
print(f"{'bucket':9} {'busy%':>6} {'max':>5} {'sys%':>5} {'max':>5} | {'nvme wMB/s':>10} {'max':>7} {'rMB/s':>6} {'max':>6} | {'zvol wMB/s':>10} {'max':>7} {'rMB/s':>6} {'max':>7} {'util max':>8} | {'psiFull max':>11}")
t = ts[1:]; b0 = (t[0] // bs) * bs
med_w = float(np.median(nvw))
while b0 < t[-1]:
    m = (t >= b0) & (t < b0 + bs)
    if m.any():
        flag = ' <==' if (nvw[m].max() > max(20 * med_w, 100) or zdu[m].max() > 60 or busy[m].max() > 3 * np.median(busy)) else ''
        print(f"{hm(b0):9} {busy[m].mean():6.1f} {busy[m].max():5.1f} {sysp[m].mean():5.1f} {sysp[m].max():5.1f} | {nvw[m].mean():10.1f} {nvw[m].max():7.1f} {nvr[m].mean():6.1f} {nvr[m].max():6.1f} | "
              f"{zdw[m].mean():10.1f} {zdw[m].max():7.1f} {zdr[m].mean():6.1f} {zdr[m].max():7.1f} {zdu[m].max():8.1f} | {ios[m].max():11.1f}{flag}")
    b0 += bs
