#!/usr/bin/env python3
"""Compare an event window with a baseline window on one node.

    night_event.py <node.pkl> <event from> <event to> <baseline from> <baseline to>

B metrics: every 10 s interval that overlaps the event, next to the baseline
distribution of the same metric. A metrics (per-process CPU and I/O, ZFS
latency histograms, transaction groups, network): the A intervals that
overlap the event, next to the per-interval baseline mean."""
import sys

import numpy as np

from night_lib import DS, T, hms, load

d = load(sys.argv[1])
e0, e1, b0, b1 = (T(x) for x in sys.argv[2:6])
B, A = d["B"], d["A"]


def series():
    """name -> (ts_end, values per interval)"""
    out = {}
    c = B["cpu"]
    ts = c["ts"]
    dv = np.diff(c["cpu"], axis=0)
    tot = dv[:, :8].sum(axis=1)
    out["cpu busy %"] = (ts[1:], 100 * (1 - (dv[:, 3] + dv[:, 4]) / tot))
    out["cpu user+nice %"] = (ts[1:], 100 * (dv[:, 0] + dv[:, 1]) / tot)
    out["cpu system %"] = (ts[1:], 100 * dv[:, 2] / tot)
    out["cpu irq+softirq %"] = (ts[1:], 100 * (dv[:, 5] + dv[:, 6]) / tot)
    out["cpu iowait %"] = (ts[1:], 100 * dv[:, 4] / tot)
    ncpu = sum(1 for k in c if k.startswith("cpu") and k != "cpu")
    percpu = []
    for i in range(ncpu):
        v = np.diff(c["cpu%d" % i], axis=0)
        percpu.append(100 * (1 - (v[:, 3] + v[:, 4]) / v[:, :8].sum(axis=1)))
    out["busiest cpu busy %"] = (ts[1:], np.max(percpu, axis=0))
    sm = B["stat_misc"]
    dt = np.diff(sm["ts"])
    out["context switches /s"] = (sm["ts"][1:], np.diff(sm["ctxt"]) / dt)
    out["forks /s"] = (sm["ts"][1:], np.diff(sm["processes"]) / dt)
    out["procs blocked (inst)"] = (sm["ts"][1:], sm["procs_blocked"][1:])
    la = B["loadavg"]
    out["runnable tasks (inst)"] = (la["ts"][1:], la["running"][1:])
    for name, key, label in (("psi_io", "some_total", "psi io some %"), ("psi_io", "full_total", "psi io full %"),
                             ("psi_cpu", "some_total", "psi cpu some %"), ("psi_memory", "some_total", "psi mem some %"),
                             ("psi_memory", "full_total", "psi mem full %")):
        k = B[name]
        out[label] = (k["ts"][1:], np.diff(k[key]) / np.diff(k["ts"]) / 1e4)
    for dev in ("vdb", "vdc", "zd0", "zd16"):
        if dev not in B["disk"]:
            continue
        k = B["disk"][dev]
        dt = np.diff(k["ts"])
        v = np.diff(k["v"], axis=0)
        out[dev + " write MB/s"] = (k["ts"][1:], v[:, DS["wr_sec"]] * 512 / 1e6 / dt)
        out[dev + " write IO/s"] = (k["ts"][1:], v[:, DS["wr_ios"]] / dt)
        out[dev + " read MB/s"] = (k["ts"][1:], v[:, DS["rd_sec"]] * 512 / 1e6 / dt)
        out[dev + " read IO/s"] = (k["ts"][1:], v[:, DS["rd_ios"]] / dt)
        if dev.startswith("vd"):
            out[dev + " flush /s"] = (k["ts"][1:], v[:, DS["fl_ios"]] / dt)
            out[dev + " util %"] = (k["ts"][1:], v[:, DS["io_ms"]] / dt / 10)
            with np.errstate(divide="ignore", invalid="ignore"):
                out[dev + " write await ms"] = (k["ts"][1:], np.where(v[:, DS["wr_ios"]] > 0, v[:, DS["wr_ms"]] / v[:, DS["wr_ios"]], 0))
    for o in B["objset"].values():
        dt = np.diff(o["ts"])
        nm = o["dataset"]
        out["zfs %s written MB/s" % nm] = (o["ts"][1:], np.diff(o["nwritten"]) / 1e6 / dt)
        out["zfs %s read MB/s" % nm] = (o["ts"][1:], np.diff(o["nread"]) / 1e6 / dt)
    z = B["zfs_zil"]
    dt = np.diff(z["ts"])
    out["zil commits /s"] = (z["ts"][1:], np.diff(z["zil_commit_count"]) / dt)
    out["zil bytes MB/s"] = (z["ts"][1:], np.diff(z["zil_itx_metaslab_normal_bytes"]) / 1e6 / dt)
    x = B["zfs_dmu_tx"]
    dt = np.diff(x["ts"])
    out["dmu_tx assigned /s"] = (x["ts"][1:], np.diff(x["dmu_tx_assigned"]) / dt)
    out["dmu_tx dirty_delay (count)"] = (x["ts"][1:], np.diff(x["dmu_tx_dirty_delay"]))
    out["dmu_tx dirty_throttle+over_max (count)"] = (x["ts"][1:], np.diff(x["dmu_tx_dirty_throttle"]) + np.diff(x["dmu_tx_dirty_over_max"]))
    a = B["zfs_arcstats"]
    dt = np.diff(a["ts"])
    out["arc size GiB (inst)"] = (a["ts"][1:], a["size"][1:] / 2**30)
    out["arc hits /s"] = (a["ts"][1:], np.diff(a["hits"]) / dt)
    out["arc misses /s"] = (a["ts"][1:], np.diff(a["misses"]) / dt)
    out["arc memory_throttle (count)"] = (a["ts"][1:], np.diff(a["memory_throttle_count"]))
    io = B["zfs_persist_iostats"]
    dt = np.diff(io["ts"])
    out["pool arc_write MB/s"] = (io["ts"][1:], np.diff(io["arc_write_bytes"]) / 1e6 / dt)
    out["pool arc_read MB/s"] = (io["ts"][1:], np.diff(io["arc_read_bytes"]) / 1e6 / dt)
    m = B["meminfo"]
    for key in ("MemFree", "MemAvailable", "Cached", "Dirty", "Writeback", "AnonPages", "Slab", "SUnreclaim"):
        out["mem %s MiB (inst)" % key] = (m["ts"][1:], m[key][1:] / 1024)
    v = B["vmstat"]
    dt = np.diff(v["ts"])
    out["vm pgpgout MB/s"] = (v["ts"][1:], np.diff(v["pgpgout"]) / 1024 / dt)
    out["vm pgmajfault /s"] = (v["ts"][1:], np.diff(v["pgmajfault"]) / dt)
    out["vm pgscan (kswapd+direct) /s"] = (v["ts"][1:], (np.diff(v["pgscan_kswapd"]) + np.diff(v["pgscan_direct"])) / dt)
    for path, label in (("", "cgroup root"), ("kubepods", "cgroup kubepods"), ("eve/services/kube", "cgroup eve kube (k3s)"),
                        ("eve/services/pillar", "cgroup eve pillar")):
        if path in B["cgmem"]:
            k = B["cgmem"][path]
            out["%s rss MiB (inst)" % label] = (k["ts"][1:], k["total_rss"][1:] / 2**20)
            out["%s cache MiB (inst)" % label] = (k["ts"][1:], k["total_cache"][1:] / 2**20)
    for key, s in B["pid"].items():
        pid, kind = key.split("/")
        comm = B["pidcomm"].get(int(pid), "?")
        if kind == "stat" and comm.startswith("qemu"):
            dt = np.diff(s["ts"])
            out["qemu %s cpu %% of one core" % pid] = (s["ts"][1:], (np.diff(s["utime"]) + np.diff(s["stime"])) / dt)
        if kind == "io" and comm.startswith("qemu"):
            dt = np.diff(s["ts"])
            out["qemu %s write MB/s" % pid] = (s["ts"][1:], np.diff(s["write_bytes"]) / 1e6 / dt)
    return out


S = series()
ev_ts = None
print("%-40s | %8s %8s %8s %8s %8s | event intervals (end time)" % ("B metric (per ~10 s interval)", "base p50", "mean", "p95", "p99", "max"))
for name, (ts, v) in S.items():
    bm = (ts >= b0) & (ts < b1)
    # intervals overlapping the event: end after e0, start before e1
    start = np.concatenate(([ts[0] - 10], ts[:-1]))
    em = (ts > e0) & (start < e1)
    if ev_ts is None:
        ev_ts = ts[em]
        print("%-40s | %8s %8s %8s %8s %8s | %s" % ("", "", "", "", "", "", " ".join("%8s" % hms(t) for t in ev_ts)))
    if not bm.any():
        continue
    q = np.percentile(v[bm], [50, 95, 99, 100])
    print("%-40s | %8.2f %8.2f %8.2f %8.2f %8.2f | %s" % (name[:40], q[0], v[bm].mean(), q[1], q[2], q[3],
                                                         " ".join("%8.2f" % x for x in v[em])))

# ---- A section: per-process CPU and I/O ----


def a_intervals(samples):
    """[(t_start, t_end, prev, cur)] for consecutive A samples."""
    return [(samples[i - 1][1], samples[i][1], samples[i - 1][2], samples[i][2]) for i in range(1, len(samples))]


def group(cmd):
    c = cmd.split()[0] if cmd else "?"
    c = c.rsplit("/", 1)[-1]
    if cmd.startswith("["):
        c = cmd.strip("[]").split("/")[0].split(":")[0]
        c = "[" + c.rstrip("-0123456789") + "]"
    if c in ("k3s", "containerd-shim-runc-v2", "longhorn", "longhorn-manager"):
        parts = cmd.split()
        if c == "k3s":
            c = "k3s " + (parts[1] if len(parts) > 1 else "")
        elif c == "longhorn":
            c = "longhorn " + " ".join(p for p in parts[1:4] if not p.startswith("-"))[:40]
    return c[:44]


def accumulate(ivs, t0, t1, field, namer):
    """Sum of per-process counter deltas over intervals overlapping [t0,t1); returns (dict, seconds, n)."""
    acc, secs, n = {}, 0.0, 0
    for (ta, tb, prev, cur) in ivs:
        if not (tb > t0 and ta < t1):
            continue
        secs += tb - ta
        n += 1
        for pid, rec in cur.items():
            new = field(rec)
            old = field(prev[pid]) if pid in prev and namer(prev[pid]) == namer(rec) else 0
            dlt = new - old
            if dlt > 0:
                g = namer(rec)
                acc[g] = acc.get(g, 0) + dlt
    return acc, secs, n


ps_iv = a_intervals(A["ps"])
ev, es, en = accumulate(ps_iv, e0, e1, lambda r: r[1], lambda r: group(r[2]))
bs, bsec, bn = accumulate(ps_iv, b0, b1, lambda r: r[1], lambda r: group(r[2]))
print("\nper-process CPU from 'ps auxwww' (TIME has 1 s resolution): event = %d A intervals, %.0f s; baseline %d intervals" % (en, es, bn))
print("  %-46s %12s %12s %10s" % ("process group", "event %core", "base %core", "extra cpu-s"))
rows = []
for g in set(ev) | set(bs):
    e = 100 * ev.get(g, 0) / es
    b = 100 * bs.get(g, 0) / bsec
    rows.append((ev.get(g, 0) - bs.get(g, 0) / bsec * es, g, e, b))
tot_e = 100 * sum(ev.values()) / es
tot_b = 100 * sum(bs.values()) / bsec
for extra, g, e, b in sorted(rows, reverse=True)[:14]:
    print("  %-46s %12.1f %12.1f %10.1f" % (g, e, b, extra))
print("  %-46s %12.1f %12.1f %10.1f" % ("ALL PROCESSES", tot_e, tot_b, (tot_e - tot_b) * es / 100))

io_iv = a_intervals(A["procio"])
for label, fld in (("write_bytes", 5), ("read_bytes", 4)):
    ev, es, en = accumulate(io_iv, e0, e1, lambda r: r[fld], lambda r: r[7].rstrip("-0123456789"))
    bs, bsec, bn = accumulate(io_iv, b0, b1, lambda r: r[fld], lambda r: r[7].rstrip("-0123456789"))
    print("\nper-process %s (storage layer; includes reaped children): event %.0f s vs baseline" % (label, es))
    print("  %-30s %14s %16s %12s" % ("comm", "event MB", "base MB/same len", "extra MB"))
    rows = []
    for g in set(ev) | set(bs):
        e = ev.get(g, 0) / 1e6
        b = bs.get(g, 0) / 1e6 / bsec * es
        rows.append((e - b, g, e, b))
    for extra, g, e, b in sorted(rows, reverse=True)[:8]:
        if abs(extra) >= 0.05:
            print("  %-30s %14.2f %16.2f %12.2f" % (g, e, b, extra))

# ---- ZFS transaction groups ----
print("\ntransaction groups that were open or syncing during the event (times relative to the first B sample are from birth, ns since boot):")
tx = A["txgs"]
birth0 = None
seen = A["txgs_first_seen"]
ids = sorted(tx)
# map birth (ns since boot) to wall clock using the first-seen time of the newest txg in each sample is imprecise;
# use uptime offset estimated from the kstat snapshot time instead: txg birth of the open txg <= sample time.
off = min(seen[i] - tx[i][1][0] / 1e9 for i in ids)  # wall = birth/1e9 + off (upper bound, tight for the newest)
base = [tx[i][1] for i in ids if b0 <= tx[i][1][0] / 1e9 + off < b1 and tx[i][0] == "C"]
if base:
    arr = np.array(base, dtype=float)
    print("  baseline (%d txgs): ndirty MB p50 %.2f max %.2f | nwritten MB p50 %.2f max %.2f | writes p50 %.0f | open s p50 %.2f | sync ms p50 %.1f p95 %.1f max %.1f"
          % (len(base), np.median(arr[:, 1]) / 1e6, arr[:, 1].max() / 1e6, np.median(arr[:, 3]) / 1e6, arr[:, 3].max() / 1e6,
             np.median(arr[:, 5]), np.median(arr[:, 6]) / 1e9, np.median(arr[:, 9]) / 1e6, np.percentile(arr[:, 9], 95) / 1e6, arr[:, 9].max() / 1e6))
print("  %-8s %-9s %2s %10s %10s %10s %7s %7s %9s %9s %9s %9s" % ("txg", "born", "st", "ndirty MB", "nread MB", "nwrit MB", "reads", "writes", "open s", "quiesce ms", "wait ms", "sync ms"))
for i in ids:
    st, r = tx[i]
    w = r[0] / 1e9 + off
    if e0 - 6 <= w < e1 + 6:
        print("  %-8d %-9s %2s %10.2f %10.2f %10.2f %7d %7d %9.2f %9.3f %9.3f %9.1f" % (i, hms(w), st, r[1] / 1e6, r[2] / 1e6, r[3] / 1e6, r[4], r[5], r[6] / 1e9, r[7] / 1e6, r[8] / 1e6, r[9] / 1e6))

# ---- latency histograms ----
zh = A["zhist"]
cols = ["total_wait rd", "total_wait wr", "disk_wait rd", "disk_wait wr", "syncq rd", "syncq wr", "asyncq rd", "asyncq wr", "scrub", "trim", "rebuild"]
labels = zh[0][3]


def hist_delta(t0, t1):
    acc, secs = None, 0.0
    for i in range(1, len(zh)):
        ta, tb = zh[i - 1][1], zh[i][1]
        if tb > t0 and ta < t1 and zh[i][2].shape == zh[i - 1][2].shape:
            dlt = zh[i][2] - zh[i - 1][2]
            acc = dlt if acc is None else acc + dlt
            secs += tb - ta
    return acc, secs


def pct(h, col, p):
    c = np.cumsum(h[:, col])
    if c[-1] <= 0:
        return "-"
    return labels[int(np.searchsorted(c, p * c[-1]))]


he, hes = hist_delta(e0, e1)
hb, hbs = hist_delta(b0, b1)
print("\nzpool iostat -w latency histograms, I/Os per second and bucket holding the percentile (bucket label = upper bound):")
print("  %-16s | %10s %8s %8s %8s | %10s %8s %8s %8s" % ("", "event io/s", "p50", "p99", "max", "base io/s", "p50", "p99", "max"))
for ci in (1, 3, 5, 7, 0, 2):
    def mx(h):
        nz = np.nonzero(h[:, ci])[0]
        return labels[nz[-1]] if len(nz) else "-"
    print("  %-16s | %10.1f %8s %8s %8s | %10.1f %8s %8s %8s" % (cols[ci], he[:, ci].sum() / hes, pct(he, ci, .5), pct(he, ci, .99), mx(he),
                                                               hb[:, ci].sum() / hbs, pct(hb, ci, .5), pct(hb, ci, .99), mx(hb)))

# ---- network ----
nd = A["netdev"]
print("\nnetwork, MB/s (rx / tx) over the A intervals overlapping the event vs baseline:")


def net(t0, t1):
    acc, secs = {}, 0.0
    for i in range(1, len(nd)):
        ta, tb = nd[i - 1][1], nd[i][1]
        if tb > t0 and ta < t1:
            secs += tb - ta
            for dev, r in nd[i][2].items():
                if dev in nd[i - 1][2]:
                    p = nd[i - 1][2][dev]
                    a = acc.setdefault(dev, [0, 0])
                    a[0] += r[0] - p[0]
                    a[1] += r[3] - p[3]
    return {k: (v[0] / 1e6 / secs, v[1] / 1e6 / secs) for k, v in acc.items()}


ne, nb = net(e0, e1), net(b0, b1)
for dev in sorted(ne, key=lambda k: -(ne[k][0] + ne[k][1]))[:6]:
    b = nb.get(dev, (0, 0))
    print("  %-14s event %7.3f / %7.3f   baseline %7.3f / %7.3f" % (dev, ne[dev][0], ne[dev][1], b[0], b[1]))
