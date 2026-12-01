#!/usr/bin/env python3
"""Sample-by-sample view of one node: night_zoom.py <node.pkl> <from> <to>

One line per B sample (the interval that ends at the printed time)."""
import sys

import numpy as np

from night_lib import CPU_FIELDS, DS, T, hms, load

d = load(sys.argv[1])
t0, t1 = T(sys.argv[2]), T(sys.argv[3])
B = d["B"]
print(d["init"].get("lsblk", "")[:1500])
print("datasets:", {k: v["dataset"] for k, v in B["objset"].items()})
c = B["cpu"]
ts = c["ts"]
idx = [i for i in range(1, len(ts)) if t0 <= ts[i] < t1]


def at(series, key, i_ts):
    j = int(np.searchsorted(series["ts"], i_ts - 0.5))
    return j


disks = [k for k in ("vdb", "vdc") if k in B["disk"]]
zds = sorted(k for k in B["disk"] if k.startswith("zd") and "p" not in k)
objs = sorted(B["objset"], key=lambda k: B["objset"][k]["dataset"])
hdr = "end      dt   | busy  usr  sys sirq iowt | " + " ".join("%s:wMB  w/s  fl/s rMB" % x for x in disks)
hdr += " | " + " ".join("%s:wMB rMB" % z for z in zds)
hdr += " | " + " ".join("%s:wMB" % B["objset"][o]["dataset"].split("/")[-1][:8] for o in objs)
hdr += " | zilcmt/s txdelay | psi io-some/full% cpu% mem% | dirtyMB"
print(hdr)
for i in idx:
    dt = ts[i] - ts[i - 1]
    dv = c["cpu"][i] - c["cpu"][i - 1]
    tot = dv[:8].sum()
    p = {k: 100 * dv[n] / tot for n, k in enumerate(CPU_FIELDS)}
    row = "%s %4.1f | %4.1f %4.1f %4.1f %4.1f %4.1f |" % (hms(ts[i]), dt, 100 - p["idle"] - p["iowait"],
                                                          p["user"] + p["nice"], p["system"], p["irq"] + p["softirq"], p["iowait"])
    for x in disks:
        k = B["disk"][x]
        j = at(k, None, ts[i])
        dd = (k["v"][j] - k["v"][j - 1]) / (k["ts"][j] - k["ts"][j - 1])
        row += " %7.2f %5.0f %5.1f %5.2f" % (dd[DS["wr_sec"]] * 512 / 1e6, dd[DS["wr_ios"]], dd[DS["fl_ios"]], dd[DS["rd_sec"]] * 512 / 1e6)
    row += " |"
    for z in zds:
        k = B["disk"][z]
        j = at(k, None, ts[i])
        dd = (k["v"][j] - k["v"][j - 1]) / (k["ts"][j] - k["ts"][j - 1])
        row += " %7.2f %5.2f" % (dd[DS["wr_sec"]] * 512 / 1e6, dd[DS["rd_sec"]] * 512 / 1e6)
    row += " |"
    for o in objs:
        k = B["objset"][o]
        j = at(k, None, ts[i])
        row += " %8.2f" % ((k["nwritten"][j] - k["nwritten"][j - 1]) / (k["ts"][j] - k["ts"][j - 1]) / 1e6)
    z = B["zfs_zil"]
    j = at(z, None, ts[i])
    x = B["zfs_dmu_tx"]
    jx = at(x, None, ts[i])
    row += " | %7.1f %6d" % ((z["zil_commit_count"][j] - z["zil_commit_count"][j - 1]) / dt,
                             x["dmu_tx_dirty_delay"][jx] - x["dmu_tx_dirty_delay"][jx - 1])
    ps = []
    for name, key in (("psi_io", "some_total"), ("psi_io", "full_total"), ("psi_cpu", "some_total"), ("psi_memory", "some_total")):
        k = B[name]
        j = at(k, None, ts[i])
        ps.append((k[key][j] - k[key][j - 1]) / (k["ts"][j] - k["ts"][j - 1]) / 1e4)
    m = B["meminfo"]
    j = at(m, None, ts[i])
    row += " | %5.2f %5.2f %5.2f %5.2f | %6.1f" % (*ps, m["Dirty"][j] / 1024)
    print(row)
