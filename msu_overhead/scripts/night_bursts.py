#!/usr/bin/env python3
"""List the B intervals of the idle part of the night that stand out.

    night_bursts.py <node.pkl> <from> <to>

An interval stands out when the pool's write rate, read rate or the CPU busy
share exceeds the median of the window by a wide margin. Prints the baseline
distribution first."""
import sys

import numpy as np

from night_lib import DS, T, hms, load

d = load(sys.argv[1])
t0, t1 = T(sys.argv[2]), T(sys.argv[3])
B = d["B"]
k = B["disk"]["vdb"]
ts = k["ts"]
dt = np.diff(ts)
wr = np.diff(k["v"][:, DS["wr_sec"]]) * 512 / 1e6 / dt
rd = np.diff(k["v"][:, DS["rd_sec"]]) * 512 / 1e6 / dt
c = B["cpu"]
dv = np.diff(c["cpu"], axis=0)
busy = 100 * (1 - (dv[:, 3] + dv[:, 4]) / dv[:, :8].sum(axis=1))
objs = {v["dataset"]: v for v in B["objset"].values()}
te = ts[1:]
m = (te >= t0) & (te < t1)


def dist(name, v):
    q = np.percentile(v[m], [0, 50, 95, 99, 100])
    print("  %-22s min %7.2f  p50 %7.2f  p95 %7.2f  p99 %7.2f  max %7.2f  mean %7.2f" % (name, *q, v[m].mean()))


print("baseline over %s..%s (%d intervals):" % (sys.argv[2], sys.argv[3], m.sum()))
dist("vdb write MB/s", wr)
dist("vdb read MB/s", rd)
dist("cpu busy %", busy[: len(te)])
print("intervals with vdb write > 2 MB/s or read > 2 MB/s:")
for i in np.nonzero(m & ((wr > 2.0) | (rd > 2.0)))[0]:
    row = "  %s dt %4.1f  wr %6.2f MB/s rd %6.2f MB/s busy %5.1f%% |" % (hms(te[i]), dt[i], wr[i], rd[i], busy[i])
    for name, o in sorted(objs.items()):
        j = int(np.searchsorted(o["ts"], te[i] - 0.5))
        row += " %s %.1f MB" % (name.split("/")[-1], (o["nwritten"][j] - o["nwritten"][j - 1]) / 1e6)
    print(row)
