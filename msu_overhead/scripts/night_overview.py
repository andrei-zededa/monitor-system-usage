#!/usr/bin/env python3
"""Coarse timeline of one node: night_overview.py <node.pkl> [bucket seconds] [from] [to]"""
import sys

import numpy as np

from night_lib import DS, T, cpu_pct, delta, dhm, hms, load, ncpu

d = load(sys.argv[1])
bucket = int(sys.argv[2]) if len(sys.argv) > 2 else 1800
B = d["B"]
ts = B["cpu"]["ts"]
t0 = T(sys.argv[3]) if len(sys.argv) > 3 else ts[0]
t1 = T(sys.argv[4]) if len(sys.argv) > 4 else ts[-1]
n = ncpu(d)
print("node cpus=%d samples=%d  %s .. %s  max B gap %.1fs" % (n, len(ts), dhm(ts[0]), dhm(ts[-1]), np.diff(ts).max()))
disks = [x for x in ("vda", "vdb", "vdc") if x in B["disk"]]
print(" time     | busy%% usr  sys  sirq iowt | psi-io some/full%% cpu-some%% | "
      + " | ".join("%s rMB/s wMB/s w/s util%%" % x for x in disks) + " | MemAvail GiB  ARC GiB  Dirty MiB | load1")
t = t0
fmt = hms if bucket < 600 else dhm
while t < t1:
    e = min(t + bucket, t1)
    c = cpu_pct(d, t, e)
    row = "%s | %5.1f %4.1f %4.1f %4.1f %4.1f" % (fmt(t), c["busy"], c["user"] + c["nice"], c["system"],
                                                    c["softirq"] + c["irq"], c["iowait"])
    p = B["psi_io"]
    ds, dt = delta(p["ts"], p["some_total"], t, e)
    df, _ = delta(p["ts"], p["full_total"], t, e)
    pc = B["psi_cpu"]
    dc, _ = delta(pc["ts"], pc["some_total"], t, e)
    dt = max(dt, 1e-9)
    row += " | %6.2f %6.2f %7.2f" % (ds / dt / 1e4, df / dt / 1e4, dc / dt / 1e4)
    for x in disks:
        k = B["disk"][x]
        v = k["v"]
        g = lambda col: delta(k["ts"], v[:, DS[col]], t, e)[0]
        row += " | %8.2f %6.2f %5.0f %5.1f" % (g("rd_sec") * 512 / dt / 1e6, g("wr_sec") * 512 / dt / 1e6,
                                               g("wr_ios") / dt, g("io_ms") / dt / 10)
    m = B["meminfo"]
    i = min(int(np.searchsorted(m["ts"], e)), len(m["ts"]) - 1)
    a = B["zfs_arcstats"]
    j = min(int(np.searchsorted(a["ts"], e)), len(a["ts"]) - 1)
    l = B["loadavg"]
    li = (l["ts"] >= t) & (l["ts"] < e)
    row += " | %8.2f %8.2f %8.1f | %5.2f" % (m["MemAvailable"][i] / 1048576, a["size"][j] / 2**30,
                                            m["Dirty"][i] / 1024, l["l1"][li].mean() if li.any() else 0)
    print(row)
    t = e
