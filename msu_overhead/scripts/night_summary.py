#!/usr/bin/env python3
"""Headline numbers for a set of 30 s event windows, per node.

    night_summary.py <out.json> <baseline from> <baseline to> <node.pkl>... -- <label>=<from> ...

Each event is the three B intervals (one full A/B/B collection cycle, ~30 s)
that follow <from>. It is compared with every run of three consecutive
intervals in the baseline window, so that the collector's own 3-interval CPU
pattern cancels out."""
import json
import sys

import numpy as np

from night_lib import DS, T, hms, load

args = sys.argv[1:]
out_path, b0, b1 = args[0], T(args[1]), T(args[2])
sep = args.index("--")
pkls, events = args[3:sep], [a.split("=", 1) for a in args[sep + 1:]]


def metrics(d):
    """name -> (ts_end, per-interval amount, unit); amounts are totals per interval so they can be summed."""
    B = d["B"]
    m = {}
    c = B["cpu"]
    dv = np.diff(c["cpu"], axis=0) / 100.0  # seconds
    ncpu = sum(1 for k in c if k.startswith("cpu") and k != "cpu")
    m["cpu_busy_s"] = (c["ts"][1:], dv[:, :8].sum(axis=1) - dv[:, 3] - dv[:, 4])
    m["cpu_iowait_s"] = (c["ts"][1:], dv[:, 4])
    m["wall_s"] = (c["ts"][1:], np.diff(c["ts"]))
    for dev in ("vdb", "vdc"):
        k = B["disk"][dev]
        v = np.diff(k["v"], axis=0)
        m[dev + "_write_MB"] = (k["ts"][1:], v[:, DS["wr_sec"]] * 512 / 1e6)
        m[dev + "_read_MB"] = (k["ts"][1:], v[:, DS["rd_sec"]] * 512 / 1e6)
        m[dev + "_write_ios"] = (k["ts"][1:], v[:, DS["wr_ios"]])
        m[dev + "_flushes"] = (k["ts"][1:], v[:, DS["fl_ios"]])
        m[dev + "_busy_s"] = (k["ts"][1:], v[:, DS["io_ms"]] / 1000)
    for o in B["objset"].values():
        nm = o["dataset"].split("/")[-1] if "/" in o["dataset"] else "pool_root"
        m["zfs_%s_written_MB" % nm] = (o["ts"][1:], np.diff(o["nwritten"]) / 1e6)
        m["zfs_%s_read_MB" % nm] = (o["ts"][1:], np.diff(o["nread"]) / 1e6)
    z = B["zfs_zil"]
    m["zil_commits"] = (z["ts"][1:], np.diff(z["zil_commit_count"]))
    m["zil_MB"] = (z["ts"][1:], np.diff(z["zil_itx_metaslab_normal_bytes"]) / 1e6)
    x = B["zfs_dmu_tx"]
    m["dmu_tx_dirty_delay"] = (x["ts"][1:], np.diff(x["dmu_tx_dirty_delay"]))
    for name, key in (("psi_io", "some_total"), ("psi_io", "full_total"), ("psi_cpu", "some_total"), ("psi_memory", "some_total")):
        k = B[name]
        m["%s_%s_s" % (name, key.split("_")[0])] = (k["ts"][1:], np.diff(k[key]) / 1e6)
    mi = B["meminfo"]
    m["_mem_available_MiB"] = (mi["ts"][1:], mi["MemAvailable"][1:] / 1024)
    m["_mem_cached_MiB"] = (mi["ts"][1:], mi["Cached"][1:] / 1024)
    m["_mem_anon_MiB"] = (mi["ts"][1:], mi["AnonPages"][1:] / 1024)
    a = B["zfs_arcstats"]
    m["_arc_size_MiB"] = (a["ts"][1:], a["size"][1:] / 2**20)
    return m, ncpu


def roll3(v):
    return v[:-2] + v[1:-1] + v[2:]


res = {}
for p in pkls:
    node = p.rsplit("/", 1)[-1].split(".")[0]
    d = load(p)
    M, ncpu = metrics(d)
    res[node] = {"ncpu": ncpu, "events": {}, "baseline": {}}
    for name, (ts, v) in M.items():
        bm = np.nonzero((ts >= b0) & (ts < b1))[0]
        if name.startswith("_"):
            w = v[bm]
        else:
            w = roll3(v[bm[0]:bm[-1] + 1])
        q = np.percentile(w, [50, 95, 99, 100])
        res[node]["baseline"][name] = {"mean": float(w.mean()), "p50": float(q[0]), "p95": float(q[1]), "p99": float(q[2]),
                                       "max": float(q[3]), "min": float(w.min())}
    for label, start in events:
        t = T(start)
        e = {}
        for name, (ts, v) in M.items():
            i = int(np.searchsorted(ts, t, side="right"))  # first interval ending after t
            # shift one back if that interval started after t (so that t is inside the first interval)
            if name.startswith("_"):
                e[name] = {"min": float(v[i:i + 3].min()), "max": float(v[i:i + 3].max())}
            else:
                e[name] = float(v[i:i + 3].sum())
            if name == "wall_s":
                e["_first_interval_end"] = hms(ts[i])
                e["_last_interval_end"] = hms(ts[i + 2])
        res[node]["events"][label] = e
    # transaction groups: longest sync and largest txg in each event
    tx = d["A"]["txgs"]
    seen = d["A"]["txgs_first_seen"]
    off = min(seen[i] - tx[i][1][0] / 1e9 for i in tx)
    rows = [(tx[i][1][0] / 1e9 + off, tx[i][1]) for i in sorted(tx) if tx[i][0] == "C"]
    base = np.array([r for (w, r) in rows if b0 <= w < b1], dtype=float)
    res[node]["baseline"]["txg"] = {"n": len(base), "ndirty_MB_p50": float(np.median(base[:, 1]) / 1e6), "ndirty_MB_max": float(base[:, 1].max() / 1e6),
                                    "nwritten_MB_p50": float(np.median(base[:, 3]) / 1e6), "nwritten_MB_max": float(base[:, 3].max() / 1e6),
                                    "sync_ms_p50": float(np.median(base[:, 9]) / 1e6), "sync_ms_p99": float(np.percentile(base[:, 9], 99) / 1e6),
                                    "sync_ms_max": float(base[:, 9].max() / 1e6)}
    for label, start in events:
        t = T(start)
        ev = np.array([r for (w, r) in rows if t - 6 <= w < t + 30], dtype=float)
        res[node]["events"][label]["txg"] = {"n": len(ev), "ndirty_MB_max": float(ev[:, 1].max() / 1e6), "nwritten_MB_max": float(ev[:, 3].max() / 1e6),
                                             "nwritten_MB_sum": float(ev[:, 3].sum() / 1e6), "sync_ms_max": float(ev[:, 9].max() / 1e6)}

with open(out_path, "w") as fh:
    json.dump(res, fh, indent=1, sort_keys=True)

names = ["wall_s", "cpu_busy_s", "cpu_iowait_s", "vdb_write_MB", "vdb_write_ios", "vdb_flushes", "vdb_read_MB", "vdb_busy_s",
         "zfs_etcd-storage_written_MB", "zfs_vault_written_MB", "zfs_vault_read_MB", "zil_commits", "zil_MB", "dmu_tx_dirty_delay",
         "psi_io_some_s", "psi_io_full_s", "psi_cpu_some_s", "psi_memory_some_s"]
for node, r in res.items():
    print("== %s (%d CPUs): totals per ~30 s window; baseline = all 30 s windows in the baseline period" % (node, r["ncpu"]))
    print("  %-30s %9s %9s %9s %9s | %s" % ("metric", "base p50", "mean", "p99", "max", "  ".join("%14s" % l for l, _ in events)))
    for n in names:
        b = r["baseline"][n]
        print("  %-30s %9.2f %9.2f %9.2f %9.2f | %s" % (n, b["p50"], b["mean"], b["p99"], b["max"],
                                                       "  ".join("%14.2f" % r["events"][l][n] for l, _ in events)))
    for n in ("_mem_available_MiB", "_mem_cached_MiB", "_mem_anon_MiB", "_arc_size_MiB"):
        b = r["baseline"][n]
        print("  %-30s %9.0f %9.0f %9s %9.0f | %s" % (n[1:] + " (range)", b["p50"], b["mean"], "min %.0f" % b["min"], b["max"],
                                                    "  ".join("%14s" % ("%.0f-%.0f" % (r["events"][l][n]["min"], r["events"][l][n]["max"])) for l, _ in events)))
    b = r["baseline"]["txg"]
    print("  %-30s %9.2f %9s %9s %9.2f | %s" % ("txg nwritten MB (largest)", b["nwritten_MB_p50"], "", "", b["nwritten_MB_max"],
                                               "  ".join("%14.2f" % r["events"][l]["txg"]["nwritten_MB_max"] for l, _ in events)))
    print("  %-30s %9.2f %9s %9.2f %9.2f | %s" % ("txg sync ms (longest)", b["sync_ms_p50"], "", b["sync_ms_p99"], b["sync_ms_max"],
                                                 "  ".join("%14.2f" % r["events"][l]["txg"]["sync_ms_max"] for l, _ in events)))
    print("  windows: " + "  ".join("%s=%s..%s" % (l, r["events"][l]["_first_interval_end"], r["events"][l]["_last_interval_end"]) for l, _ in events))
