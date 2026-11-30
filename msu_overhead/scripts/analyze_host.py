#!/usr/bin/env python3
"""Hypervisor-side view of one run: per node VM, QEMU CPU time and backing-LV
write load, in the same windows as the in-guest analysis.

usage: analyze_host.py <run_dir>
"""
import gzip
import json
import re
import sys
from bisect import bisect_right
from pathlib import Path

NS = 1e9
HZ = 100


def parse(path, devmap=None):
    """devmap, when given, is filled with node -> [kernel device, ...] from the sampler's M lines."""
    ticks = []
    cur = None
    node = None
    for ln in gzip.open(path, "rt"):
        k, _, rest = ln.rstrip("\n").partition(" ")
        if k == "M":
            f = rest.split()
            if devmap is not None and len(f) == 3:
                devmap.setdefault(f[0], []).append(f[2])
            continue
        if k == "T":
            cur = {"t": float(rest), "n": {}, "d": {}}
            ticks.append(cur)
        elif cur is None:
            continue
        elif k == "P":
            node = rest.split()[0]
            cur["n"][node] = {"thr": {}, "io": {}}
        elif k == "S":
            m = re.match(r"(\d+) \((.*)\) (.*)", rest)
            if not m:
                continue
            f = m.group(3).split()
            cur["n"][node]["thr"][m.group(1)] = (m.group(2), int(f[11]) + int(f[12]))
        elif k == "I":
            f = rest.split()
            cur["n"][node]["io"] = {f[i].rstrip(":"): int(f[i + 1]) for i in range(0, len(f) - 1, 2)}
        elif k == "D":
            f = rest.split()
            cur["d"][f[2]] = list(map(int, f[3:]))
    return ticks


def main(run):
    run = Path(run)
    devmap = {}
    ticks = parse(run / "host.txt.gz", devmap)
    T = [t["t"] for t in ticks]
    specs = {}
    for ln in open(run / "run.txt"):
        if ln.startswith("host_specs="):
            for sp in ln.split("=", 1)[1].split():
                n, pid, dev = sp.split("=")
                specs[n] = dev
    # dm name per node: the sampler filtered diskstats to the backing devices in spec order
    dms = sorted(ticks[0]["d"].keys())
    res = {}
    for idx, n in enumerate(sorted(specs)):
        ph = [(int(a) / NS, b) for a, b in (l.rstrip("\n").split("\t") for l in open(run / n / "phases.tsv"))]
        rows = []
        for i, (t0, name) in enumerate(ph):
            if name in ("done", "pre"):
                continue
            t1 = ph[i + 1][0] if i + 1 < len(ph) else T[-1]
            a = t0 + (12 if name != "base" else 2)  # skip SIGCONT catch-up / edges
            b = t1 - 2
            i0, i1 = bisect_right(T, a), bisect_right(T, b) - 1
            if i1 <= i0:
                continue
            A, B = ticks[i0], ticks[i1]
            el = B["t"] - A["t"]
            if n not in A["n"] or n not in B["n"]:
                continue
            ta, tb = A["n"][n]["thr"], B["n"][n]["thr"]
            tot = sum(v[1] - ta[k][1] for k, v in tb.items() if k in ta)
            vcpu = {v[0]: (v[1] - ta[k][1]) / HZ / el for k, v in tb.items() if k in ta and v[0].startswith("CPU ")}
            other = tot / HZ / el - sum(vcpu.values())
            io = {k: (B["n"][n]["io"].get(k, 0) - A["n"][n]["io"].get(k, 0)) / el for k in ("write_bytes", "read_bytes", "syscw")}
            r = dict(win=name, elapsed_s=el, qemu_cores=tot / HZ / el, vcpu0_cores=vcpu.get("CPU 0/KVM"),
                     vcpu_other_cores=sum(v for k, v in vcpu.items() if k != "CPU 0/KVM"), non_vcpu_cores=other,
                     qemu_write_MBps=io["write_bytes"] / 1e6, qemu_read_MBps=io["read_bytes"] / 1e6)
            rows.append(r)
        res[n] = rows
    # LV level. With the sampler's device map the devices of a node are summed (for a mirror
    # that is the physical write volume, twice the logical one); older runs have no map and
    # every device is reported on its own.
    ph = [(int(a) / NS, b) for a, b in (l.rstrip("\n").split("\t") for l in open(run / "n1" / "phases.tsv"))]
    groups = {"%s (%s)" % (n, "+".join(v)): v for n, v in sorted(devmap.items())} or {d: [d] for d in dms}
    dmrows = {g: [] for g in groups}
    for i, (t0, name) in enumerate(ph):
        if name in ("done", "pre"):
            continue
        t1 = ph[i + 1][0] if i + 1 < len(ph) else T[-1]
        i0, i1 = bisect_right(T, t0 + (12 if name != "base" else 2)), bisect_right(T, t1 - 2) - 1
        if i1 <= i0:
            continue
        el = ticks[i1]["t"] - ticks[i0]["t"]
        for g, members in groups.items():
            wr = ios = 0.0
            util = 0.0
            for d in members:
                dd = [y - x for x, y in zip(ticks[i0]["d"][d], ticks[i1]["d"][d])]
                wr += dd[6] * 512 / 1e6 / el
                ios += dd[4] / el
                util = max(util, dd[9] / 10 / el)
            dmrows[g].append(dict(win=name, write_MBps=wr, write_iops=ios, util_pct=util))
    out = {"qemu": res, "lv": dmrows, "specs": specs}

    def mean(v):
        return sum(v) / len(v) if v else float("nan")

    for n, rows in res.items():
        print("== %s  (QEMU process on the hypervisor, backing %s)" % (n, specs[n]))
        print("  %-6s %6s %11s %11s %12s %10s %11s" % ("win", "secs", "qemu cores", "vCPU0 cores", "other vCPUs", "non-vCPU", "wr MB/s"))
        for r in rows:
            print("  %-6s %6.0f %11.3f %11.3f %12.3f %10.3f %11.3f" % (
                r["win"], r["elapsed_s"], r["qemu_cores"], r["vcpu0_cores"] or 0, r["vcpu_other_cores"], r["non_vcpu_cores"], r["qemu_write_MBps"]))
        on = [r for r in rows if r["win"].startswith("on")]
        off = [r for r in rows if r["win"].startswith("off")]
        for key, lab in (("qemu_cores", "qemu cores"), ("vcpu0_cores", "vCPU0 cores"), ("qemu_write_MBps", "wr MB/s")):
            a, b = [r[key] or 0 for r in on], [r[key] or 0 for r in off]
            if a and b:
                print("    %-12s on %.3f  off %.3f  diff %+.3f   (on: %s | off: %s)" % (
                    lab, mean(a), mean(b), mean(a) - mean(b), " ".join("%.3f" % x for x in a), " ".join("%.3f" % x for x in b)))
    print("== backing LVs (host /proc/diskstats)")
    for d, rows in dmrows.items():
        print("  %s: " % d + "  ".join("%s %.2fMB/s %.0fiops" % (r["win"], r["write_MBps"], r["write_iops"]) for r in rows))
        on = [r for r in rows if r["win"].startswith("on")]
        off = [r for r in rows if r["win"].startswith("off")]
        if on and off:
            print("     write MB/s on %.3f off %.3f diff %+.3f | iops on %.1f off %.1f diff %+.1f" % (
                mean([r["write_MBps"] for r in on]), mean([r["write_MBps"] for r in off]),
                mean([r["write_MBps"] for r in on]) - mean([r["write_MBps"] for r in off]),
                mean([r["write_iops"] for r in on]), mean([r["write_iops"] for r in off]),
                mean([r["write_iops"] for r in on]) - mean([r["write_iops"] for r in off])))
    json.dump(out, open(run / "host_analysis.json", "w"), indent=1)


if __name__ == "__main__":
    main(sys.argv[1])
