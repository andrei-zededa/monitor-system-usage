#!/usr/bin/env python3
"""Turn the MSU capture of one node into time series for offline analysis.

    night_extract.py <msucut> <out.pkl> <file>...

The files are the segments of one msu-collect run, oldest first (msu.cbor.2
msu.cbor.1 msu.cbor), plain or .gz. The samples are read through msucut (see
msu_overhead/tools/msucut) and reduced to numbers; nothing is interpreted
here. The result is a pickled dict:

    B: sources sampled every interval, each as {"seq", "ts", <name>: array}
    A: sources sampled every third interval (ps, per-process I/O, txgs, ...)

Counters are kept as collected (cumulative); rates are computed by the
analysis scripts.
"""
import pickle
import re
import subprocess
import sys
from collections import defaultdict

import numpy as np

MATCH = (
    r"^(cat /proc/(stat|meminfo|loadavg|vmstat|diskstats|net/dev|pressure/(cpu|memory|io)|\*/io)"
    r"|cat /proc/[0-9]+/(stat|io|comm|status)"
    r"|cat /proc/spl/kstat/zfs/.*"
    r"|cat /sys/fs/cgroup/(memory|cpu)/.*"
    r"|ps auxwww|zpool .*|lsblk .*)$"
)

VMSTAT_KEYS = {
    "pgpgin", "pgpgout", "pswpin", "pswpout", "pgfault", "pgmajfault", "nr_dirty", "nr_writeback",
    "nr_free_pages", "nr_file_pages", "nr_anon_pages", "nr_slab_reclaimable", "nr_slab_unreclaimable",
    "pgscan_kswapd", "pgscan_direct", "pgsteal_kswapd", "pgsteal_direct", "allocstall_normal",
    "allocstall_movable", "compact_stall", "oom_kill", "nr_dirtied", "nr_written", "pgscan_khugepaged",
    "workingset_refault_file", "nr_shmem", "nr_mapped", "nr_kernel_stack", "nr_page_table_pages",
}
CGMEM_KEYS = {
    "total_cache", "total_rss", "total_rss_huge", "total_shmem", "total_mapped_file", "total_dirty",
    "total_writeback", "total_pgmajfault", "total_inactive_file", "total_active_file",
    "total_inactive_anon", "total_active_anon", "hierarchical_memory_limit",
}


class Series:
    """Rows of named numeric columns keyed by sequence number."""

    def __init__(self):
        self.seq, self.ts, self.rows, self.keys = [], [], [], None

    def add(self, seq, ts, kv):
        if self.keys is None:
            self.keys = list(kv)
        self.seq.append(seq)
        self.ts.append(ts)
        self.rows.append([kv.get(k, 0) for k in self.keys])

    def done(self):
        out = {"seq": np.array(self.seq, dtype=np.int64), "ts": np.array(self.ts, dtype=np.float64)}
        arr = np.array(self.rows, dtype=np.float64) if self.rows else np.zeros((0, 0))
        for i, k in enumerate(self.keys or []):
            out[k] = arr[:, i]
        return out


def kv_lines(out, keep=None, sep=None):
    kv = {}
    for line in out.split("\n"):
        p = line.split(sep)
        if len(p) < 2:
            continue
        k = p[0].rstrip(":")
        if keep is not None and k not in keep:
            continue
        try:
            kv[k] = int(p[1]) if sep is None and len(p) <= 3 else int(p[-1])
        except ValueError:
            pass
    return kv


def kstat(out):
    """A /proc/spl/kstat file: two header lines, then 'name type data'."""
    kv, name = {}, None
    for line in out.split("\n")[2:]:
        p = line.split()
        if len(p) != 3:
            continue
        if p[0] == "dataset_name":
            name = p[2]
            continue
        try:
            kv[p[0]] = int(p[2])
        except ValueError:
            pass
    return kv, name


def ps_time(s):
    days = 0
    if "-" in s:
        d, s = s.split("-", 1)
        days = int(d)
    parts = [int(x) for x in s.split(":")]
    sec = 0
    for x in parts:
        sec = sec * 60 + x
    return days * 86400 + sec


def psi(out):
    kv = {}
    for line in out.split("\n"):
        p = line.split()
        if len(p) == 5:
            kv[p[0] + "_total"] = int(p[4].split("=")[1])
            kv[p[0] + "_avg10"] = float(p[1].split("=")[1])
    return kv


def main():
    msucut, outpath, files = sys.argv[1], sys.argv[2], sys.argv[3:]
    proc = subprocess.Popen([msucut, "-match", MATCH, *files], stdout=subprocess.PIPE, bufsize=1 << 22)
    f = proc.stdout

    B = defaultdict(Series)          # name -> Series
    cpu_rows = defaultdict(list)     # cpu name -> rows
    cpu_seq, cpu_ts = [], []
    disk = defaultdict(lambda: ([], [], []))  # dev -> (seq, ts, rows)
    objset = {}                      # kstat file -> (dataset name, Series)
    cgmem, cgcpu = defaultdict(Series), defaultdict(Series)
    pidfiles = defaultdict(Series)   # (pid, kind) -> Series
    pidcomm = {}
    A = {"ps": [], "procio": [], "netdev": [], "txgs": {}, "txgs_seen": [], "ziostat": [], "zhist": [],
         "zstatus": [], "txgs_first_seen": {}}
    init = {}
    intern = {}

    n = 0
    while True:
        hdr = f.readline()
        if not hdr:
            break
        if hdr[:1] != b"\x1e":
            raise SystemExit("framing lost at record %d: %r" % (n, hdr[:80]))
        p = hdr[1:-1].split(b"\t", 5)
        ts, seq, sec, ln, cmd = int(p[0]) / 1e9, int(p[1]), p[2].decode(), int(p[4]), p[5].decode()
        out = f.read(ln).decode("utf-8", "replace")
        f.read(1)
        n += 1
        if sec == "init":
            if cmd.startswith("lsblk"):
                init.setdefault("lsblk", out)
            continue

        if cmd == "cat /proc/stat":
            cpu_seq.append(seq)
            cpu_ts.append(ts)
            misc = {}
            for line in out.split("\n"):
                q = line.split()
                if not q:
                    continue
                if q[0].startswith("cpu"):
                    cpu_rows[q[0]].append([int(x) for x in q[1:11]])
                elif q[0] in ("ctxt", "processes", "procs_running", "procs_blocked"):
                    misc[q[0]] = int(q[1])
                elif q[0] == "intr":
                    misc["intr"] = int(q[1])
            B["stat_misc"].add(seq, ts, misc)
        elif cmd == "cat /proc/meminfo":
            B["meminfo"].add(seq, ts, kv_lines(out))
        elif cmd == "cat /proc/vmstat":
            B["vmstat"].add(seq, ts, kv_lines(out, VMSTAT_KEYS))
        elif cmd == "cat /proc/loadavg":
            q = out.split()
            run, tot = q[3].split("/")
            B["loadavg"].add(seq, ts, {"l1": float(q[0]), "l5": float(q[1]), "l15": float(q[2]),
                                      "running": int(run), "threads": int(tot)})
        elif cmd.startswith("cat /proc/pressure/"):
            B["psi_" + cmd.rsplit("/", 1)[1]].add(seq, ts, psi(out))
        elif cmd == "cat /proc/diskstats":
            for line in out.split("\n"):
                q = line.split()
                if len(q) < 14 or q[2].startswith(("loop", "nbd", "ram")):
                    continue
                d = disk[q[2]]
                d[0].append(seq)
                d[1].append(ts)
                d[2].append([int(x) for x in q[3:20]] + [0] * (20 - len(q)))
        elif cmd.startswith("cat /proc/spl/kstat/zfs/"):
            name = cmd[len("cat /proc/spl/kstat/zfs/"):]
            if name.endswith("/txgs"):
                first = True
                for line in out.split("\n")[1:]:
                    q = line.split()
                    if len(q) != 12:
                        continue
                    txg = int(q[0])
                    row = [int(q[1])] + [int(x) for x in q[3:]]
                    A["txgs"][txg] = (q[2], row)
                    A["txgs_first_seen"].setdefault(txg, ts)
                    first = False
                A["txgs_seen"].append(ts)
            elif name.endswith("/state"):
                B["zpool_state"].add(seq, ts, {"online": 1 if out.strip() == "ONLINE" else 0})
            elif "/objset-" in name:
                kv, ds = kstat(out)
                if name not in objset:
                    objset[name] = [ds, Series()]
                objset[name][1].add(seq, ts, kv)
            else:
                kv, _ = kstat(out)
                B["zfs_" + name.replace("/", "_")].add(seq, ts, kv)
        elif cmd.startswith("cat /sys/fs/cgroup/memory/"):
            path = cmd[len("cat /sys/fs/cgroup/memory/"):].rsplit("/", 1)[0] if "/" in cmd[26:] else ""
            cgmem[path].add(seq, ts, kv_lines(out, CGMEM_KEYS))
        elif cmd.startswith("cat /sys/fs/cgroup/cpu/"):
            path = cmd[len("cat /sys/fs/cgroup/cpu/"):].rsplit("/", 1)[0] if "/" in cmd[23:] else ""
            cgcpu[path].add(seq, ts, kv_lines(out, {"nr_periods", "nr_throttled", "throttled_time"}))
        elif re.match(r"cat /proc/[0-9]+/", cmd):
            _, _, pid, kind = cmd.split("/")
            pid = int(pid)
            if kind == "comm":
                pidcomm[pid] = out.strip()
            elif kind == "stat":
                rp = out.rfind(")")
                q = out[rp + 2:].split()
                pidcomm.setdefault(pid, out[out.find("(") + 1:rp])
                pidfiles[(pid, "stat")].add(seq, ts, {"utime": int(q[11]), "stime": int(q[12]),
                                                     "threads": int(q[17]), "rss_pages": int(q[21]),
                                                     "guest_time": int(q[40]) if len(q) > 40 else 0})
            elif kind == "io":
                pidfiles[(pid, "io")].add(seq, ts, kv_lines(out))
            elif kind == "status":
                kv = {}
                for line in out.split("\n"):
                    if line.startswith(("VmRSS", "VmHWM", "RssAnon", "RssFile", "RssShmem", "VmSwap",
                                        "voluntary_ctxt", "nonvoluntary_ctxt", "HugetlbPages")):
                        q = line.split()
                        kv[q[0].rstrip(":")] = int(q[1])
                pidfiles[(pid, "status")].add(seq, ts, kv)
        elif cmd == "ps auxwww":
            procs = {}
            for line in out.split("\n")[1:]:
                q = line.split(None, 10)
                if len(q) < 11:
                    continue
                c = q[10][:160]
                c = intern.setdefault(c, c)
                try:
                    procs[int(q[1])] = (int(q[5]), ps_time(q[9]), c)
                except ValueError:
                    pass
            A["ps"].append((seq, ts, procs))
        elif cmd == "cat /proc/*/io":
            procs = {}
            for line in out.split("\n")[1:]:
                q = line.split(None, 8)
                if len(q) < 9:
                    continue
                c = intern.setdefault(q[8], q[8])
                procs[int(q[0])] = (int(q[1]), int(q[2]), int(q[3]), int(q[4]), int(q[5]), int(q[6]), int(q[7]), c)
            A["procio"].append((seq, ts, procs))
        elif cmd == "cat /proc/net/dev":
            devs = {}
            for line in out.split("\n")[2:]:
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                q = rest.split()
                devs[name.strip()] = (int(q[0]), int(q[1]), int(q[3]), int(q[8]), int(q[9]), int(q[11]))
            A["netdev"].append((seq, ts, devs))
        elif cmd.startswith("zpool iostat -v"):
            rows = {}
            for line in out.split("\n"):
                q = line.split()
                if len(q) >= 19 and q[0] not in ("pool", "capacity") and not q[0].startswith("-"):
                    rows[q[0]] = [0 if x == "-" else int(x) for x in q[1:]]
            A["ziostat"].append((seq, ts, rows))
        elif cmd.startswith("zpool iostat -w"):
            hist, labels = [], []
            for line in out.split("\n"):
                q = line.split()
                if len(q) == 12 and q[0][0].isdigit():
                    labels.append(q[0])
                    hist.append([int(x) for x in q[1:]])
            A["zhist"].append((seq, ts, np.array(hist, dtype=np.int64), labels))
        elif cmd.startswith("zpool status"):
            A["zstatus"].append((seq, ts, out))

    proc.wait()
    if proc.returncode != 0:
        raise SystemExit("msucut failed with %d" % proc.returncode)

    res = {"B": {k: s.done() for k, s in B.items()}, "A": A, "init": init, "records": n}
    res["B"]["cpu"] = {"seq": np.array(cpu_seq), "ts": np.array(cpu_ts)}
    for name, rows in cpu_rows.items():
        if len(rows) == len(cpu_seq):
            res["B"]["cpu"][name] = np.array(rows, dtype=np.float64)
    res["B"]["disk"] = {dev: {"seq": np.array(d[0]), "ts": np.array(d[1]), "v": np.array(d[2], dtype=np.float64)}
                        for dev, d in disk.items()}
    res["B"]["objset"] = {name: {"dataset": v[0], **v[1].done()} for name, v in objset.items()}
    res["B"]["cgmem"] = {p: s.done() for p, s in cgmem.items()}
    res["B"]["cgcpu"] = {p: s.done() for p, s in cgcpu.items()}
    res["B"]["pid"] = {"%d/%s" % k: s.done() for k, s in pidfiles.items()}
    res["B"]["pidcomm"] = pidcomm
    with open(outpath, "wb") as fh:
        pickle.dump(res, fh, protocol=5)
    print("%s: %d records, %d B samples, %d A samples" % (outpath, n, len(cpu_seq), len(A["ps"])))


if __name__ == "__main__":
    main()
