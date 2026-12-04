#!/usr/bin/env python3
"""Reduce an msu-collect capture (CBOR segments of one node) to numeric time series.

    msux.py <msucut> <out.pkl> <fromISO|-> <toISO|-> <full|lite> <file>...

Files are the segments of one run, oldest first (msu.cbor.5 ... msu.cbor.1 msu.cbor).
Samples are read through msucut (msu_overhead/tools/msucut, framed text records) and
only parsed into numbers here; counters stay cumulative and rates are computed later.
"full" keeps every source the report uses; "lite" keeps a small set that is cheap
enough to extract for the whole capture. The parsing approach follows
msu_overhead/scripts/night_extract.py, extended with a time window, smartctl,
zpool queue columns and QEMU threads.

Result (pickle of plain dicts / numpy arrays):
  B.cpu {ts, cpu, cpu0..}            B.stat {ctxt, processes, procs_running, procs_blocked, intr, softirq_*}
  B.meminfo B.vmstat B.loadavg B.psi_cpu|io|memory
  B.disk[dev] {ts, v[n,17]}          B.zfs[name] (arcstats, zil, dmu_tx, persist_iostats)
  B.objset[file] {dataset, ...}      B.cgmem[path] B.cgcpu[path]
  B.pid["<pid>/stat|io|status|schedstat"], B.pidcomm, B.tid[(pid, class)] {ts, utime, stime}
  A.ps, A.procio, A.netdev, A.txgs, A.ziostat, A.zhist, A.zstatus, A.smart[dev]
  init {lscpu, lsmem, lsblk}         text of the once-per-run inventory commands
"""
import pickle
import re
import subprocess
import sys
from collections import defaultdict

import numpy as np

FULL = (
    r"^(cat /proc/(stat|meminfo|loadavg|vmstat|diskstats|net/dev|pressure/(cpu|memory|io)|\*/io)"
    r"|cat /proc/[0-9]+/(stat|io|comm|status|schedstat)"
    r"|cat /proc/[0-9]+/task/[0-9]+/(stat|comm)"
    r"|cat /proc/spl/kstat/zfs/.*"
    r"|cat /sys/fs/cgroup/(memory|cpu)/.*"
    r"|ps auxwww|zpool .*|smartctl -x /dev/nvme.*)$"
)
LITE = (
    r"^(cat /proc/(stat|meminfo|loadavg|diskstats|pressure/(cpu|memory|io))"
    r"|cat /proc/spl/kstat/zfs/(zil|dmu_tx|arcstats|[^/]+/iostats|[^/]+/txgs|[^/]+/state)"
    r"|zpool (status|iostat -w).*|smartctl -x /dev/nvme.*)$"
)
CGMEM_KEYS = {
    "total_cache", "total_rss", "total_rss_huge", "total_shmem", "total_mapped_file", "total_dirty",
    "total_writeback", "total_pgmajfault", "total_pgfault", "total_inactive_file", "total_active_file",
    "total_inactive_anon", "total_active_anon", "hierarchical_memory_limit",
}
ZIO_COLS = ["alloc", "free", "ops_r", "ops_w", "bw_r", "bw_w", "total_wait_r", "total_wait_w", "disk_wait_r",
            "disk_wait_w", "syncq_wait_r", "syncq_wait_w", "asyncq_wait_r", "asyncq_wait_w", "scrub_wait",
            "trim_wait", "rebuild_wait", "syncq_r_pend", "syncq_r_activ", "syncq_w_pend", "syncq_w_activ",
            "asyncq_r_pend", "asyncq_r_activ", "asyncq_w_pend", "asyncq_w_activ", "scrubq_pend", "scrubq_activ",
            "trimq_pend", "trimq_activ", "rebuildq_pend", "rebuildq_activ"]
DISK_RE = re.compile(r"^(nvme\d+n\d+|sd[a-z]+|zd\d+|dm-\d+)$")


class Series:
    def __init__(self):
        self.ts, self.rows, self.keys, self.idx = [], [], None, None

    def add(self, ts, kv):
        if self.keys is None:
            self.keys = list(kv)
            self.idx = {k: i for i, k in enumerate(self.keys)}
        self.ts.append(ts)
        self.rows.append([kv.get(k, 0) for k in self.keys])

    def done(self):
        out = {"ts": np.array(self.ts, dtype=np.float64)}
        arr = np.array(self.rows, dtype=np.float64) if self.rows else np.zeros((0, 0))
        for i, k in enumerate(self.keys or []):
            out[k] = arr[:, i]
        return out


def kv_lines(out, keep=None):
    kv = {}
    for line in out.split("\n"):
        p = line.split()
        if len(p) < 2:
            continue
        k = p[0].rstrip(":")
        if keep is not None and k not in keep:
            continue
        try:
            kv[k] = int(p[1])
        except ValueError:
            try:
                kv[k] = float(p[1])
            except ValueError:
                pass
    return kv


def kstat(out):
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
    sec = 0
    for x in s.split(":"):
        sec = sec * 60 + int(x)
    return days * 86400 + sec


def psi(out):
    kv = {}
    for line in out.split("\n"):
        p = line.split()
        if len(p) == 5:
            kv[p[0] + "_total"] = int(p[4].split("=")[1])
            kv[p[0] + "_avg10"] = float(p[1].split("=")[1])
    return kv


SMART_NUM = re.compile(r"^([A-Za-z0-9 .]+?):\s+(0x[0-9a-fA-F]+|[\d,]+)(?:\s|%|$)")


def smart(out):
    kv = {}
    sect = ""
    for line in out.split("\n"):
        if line.startswith("==="):
            sect = line
            continue
        if line.startswith("SMART overall-health"):
            kv["health"] = line.split(":", 1)[1].strip()
        elif line.startswith(("Model Number", "Serial Number", "Firmware Version")):
            kv[line.split(":", 1)[0].strip()] = line.split(":", 1)[1].strip()
        elif (line.startswith(("Temperature Sensor", "Namespace 1 Utilization", "Total NVM Capacity", "Warning  Comp. Temp. Threshold",
                              "Critical Comp. Temp. Threshold")) or "SMART DATA" in sect):
            m = SMART_NUM.match(line)
            if m:
                v = m.group(2)
                kv[re.sub(r"\s+", " ", m.group(1).strip())] = int(v, 16) if v.startswith("0x") else int(v.replace(",", ""))
        if line.startswith("No Errors Logged"):
            kv["error_log"] = "No Errors Logged"
        if line.startswith("Error Information (NVMe Log"):
            kv["error_log_hdr"] = line.strip()
    return kv


def tclass(comm):
    if comm.startswith("CPU ") and comm.endswith("/KVM"):
        return "vcpu"
    if comm.startswith("IO ") or "iothread" in comm:
        return "iothread"
    if comm.startswith("vhost"):
        return "vhost"
    if comm.startswith("worker"):
        return "worker"
    return "other"


def init_info(msucut, path):
    """The inventory commands of the init section. They keep the timestamp of the start of the run and are
    replayed at the head of every segment, so they are read without a time filter from one file."""
    out = {}
    try:
        data = subprocess.run([msucut, "-sections", "init", "-match", r"^(lscpu|lsmem|lsblk .*)$", path],
                              stdout=subprocess.PIPE, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return out
    i = 0
    while i < len(data) and data[i:i + 1] == b"\x1e":
        j = data.index(b"\n", i)
        p = data[i + 1:j].split(b"\t", 5)
        ln = int(p[4])
        out.setdefault(p[5].decode().split()[0], data[j + 1:j + 1 + ln].decode("utf-8", "replace"))
        i = j + 1 + ln + 1
    return out


def main():
    if len(sys.argv) < 7 or sys.argv[5] not in ("full", "lite"):
        raise SystemExit(__doc__)
    msucut, outpath, t_from, t_to, mode, files = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6:]
    cmd = [msucut, "-match", FULL if mode == "full" else LITE]
    if t_from != "-":
        cmd += ["-from", t_from]
    if t_to != "-":
        cmd += ["-to", t_to]
    proc = subprocess.Popen(cmd + files, stdout=subprocess.PIPE, bufsize=1 << 22)
    f = proc.stdout

    B = defaultdict(Series)
    cpu_rows, cpu_ts = defaultdict(list), []
    disk = defaultdict(lambda: ([], []))
    objset = {}
    cgmem, cgcpu = defaultdict(Series), defaultdict(Series)
    pidfiles = defaultdict(Series)
    pidcomm, tidcomm = {}, {}
    tid_last = {}                      # (pid, tid) -> (utime, stime) for class accumulation
    tid_rows = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))  # seq -> (pid, class) -> [utime, stime, nthreads]
    seq_ts = {}
    A = {"ps": [], "procio": [], "netdev": [], "txgs": {}, "txgs_first_seen": {}, "txgs_seen": [], "ziostat": [],
         "zhist": [], "zstatus": [], "smart": defaultdict(list)}
    intern = {}
    n = 0
    while True:
        hdr = f.readline()
        if not hdr:
            break
        if hdr[:1] != b"\x1e":
            raise SystemExit("framing lost at record %d: %r" % (n, hdr[:80]))
        p = hdr[1:-1].split(b"\t", 5)
        ts, seq, sec, err, ln, cmd = int(p[0]) / 1e9, int(p[1]), p[2].decode(), p[3], int(p[4]), p[5].decode()
        out = f.read(ln).decode("utf-8", "replace")
        f.read(1)
        n += 1
        if sec == "init":
            continue
        if cmd == "cat /proc/stat":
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
                elif q[0] == "softirq":
                    for name, v in zip(("total", "HI", "TIMER", "NET_TX", "NET_RX", "BLOCK", "IRQ_POLL", "TASKLET",
                                        "SCHED", "HRTIMER", "RCU"), q[1:]):
                        misc["softirq_" + name] = int(v)
            B["stat"].add(ts, misc)
        elif cmd == "cat /proc/meminfo":
            B["meminfo"].add(ts, kv_lines(out))
        elif cmd == "cat /proc/vmstat":
            B["vmstat"].add(ts, kv_lines(out))
        elif cmd == "cat /proc/loadavg":
            q = out.split()
            run, tot = q[3].split("/")
            B["loadavg"].add(ts, {"l1": float(q[0]), "l5": float(q[1]), "l15": float(q[2]), "running": int(run),
                                  "threads": int(tot)})
        elif cmd.startswith("cat /proc/pressure/"):
            B["psi_" + cmd.rsplit("/", 1)[1]].add(ts, psi(out))
        elif cmd == "cat /proc/diskstats":
            for line in out.split("\n"):
                q = line.split()
                if len(q) < 14 or not DISK_RE.match(q[2]):
                    continue
                d = disk[q[2]]
                d[0].append(ts)
                d[1].append(([int(x) for x in q[3:20]] + [0] * 17)[:17])
        elif cmd.startswith("cat /proc/spl/kstat/zfs/"):
            name = cmd[len("cat /proc/spl/kstat/zfs/"):]
            if name.endswith("/txgs"):
                for line in out.split("\n")[1:]:
                    q = line.split()
                    if len(q) != 12:
                        continue
                    txg = int(q[0])
                    A["txgs"][txg] = (q[2], [int(q[1])] + [int(x) for x in q[3:]])
                    A["txgs_first_seen"].setdefault(txg, ts)
                A["txgs_seen"].append(ts)
            elif name.endswith("/state"):
                B["zpool_state"].add(ts, {"online": 1 if out.strip() == "ONLINE" else 0})
            elif "/objset-" in name:
                kv, ds = kstat(out)
                if name not in objset:
                    objset[name] = [ds, Series()]
                objset[name][1].add(ts, kv)
            else:
                kv, _ = kstat(out)
                B["zfs_" + name.replace("/", "_")].add(ts, kv)
        elif cmd.startswith("cat /sys/fs/cgroup/memory/"):
            path = cmd[len("cat /sys/fs/cgroup/memory/"):].rsplit("/", 1)[0] if "/" in cmd[26:] else ""
            cgmem[path].add(ts, kv_lines(out, CGMEM_KEYS))
        elif cmd.startswith("cat /sys/fs/cgroup/cpu/"):
            path = cmd[len("cat /sys/fs/cgroup/cpu/"):].rsplit("/", 1)[0] if "/" in cmd[23:] else ""
            cgcpu[path].add(ts, kv_lines(out, {"nr_periods", "nr_throttled", "throttled_time"}))
        elif cmd.startswith("cat /proc/") and "/task/" in cmd:
            q = cmd.split("/")
            pid, tid, kind = int(q[2]), int(q[4]), q[5]
            if kind == "comm":
                tidcomm[(pid, tid)] = out.strip()
            elif out:
                rp = out.rfind(")")
                s = out[rp + 2:].split()
                if len(s) > 12:
                    comm = tidcomm.get((pid, tid)) or out[out.find("(") + 1:rp]
                    seq_ts.setdefault(seq, ts)
                    r = tid_rows[seq][(pid, tclass(comm))]
                    r[0] += int(s[11]); r[1] += int(s[12]); r[2] += 1
        elif re.match(r"cat /proc/[0-9]+/", cmd):
            _, _, pid, kind = cmd.split("/")
            pid = int(pid)
            if kind == "comm":
                pidcomm[pid] = out.strip()
            elif kind == "stat" and out:
                rp = out.rfind(")")
                q = out[rp + 2:].split()
                pidcomm.setdefault(pid, out[out.find("(") + 1:rp])
                pidfiles[(pid, "stat")].add(ts, {"utime": int(q[11]), "stime": int(q[12]), "threads": int(q[17]),
                                                 "rss_pages": int(q[21]), "blkio_ticks": int(q[39]) if len(q) > 39 else 0,
                                                 "guest_time": int(q[40]) if len(q) > 40 else 0})
            elif kind == "io":
                pidfiles[(pid, "io")].add(ts, kv_lines(out))
            elif kind == "schedstat":
                q = out.split()
                if len(q) == 3:
                    pidfiles[(pid, "schedstat")].add(ts, {"run_ns": int(q[0]), "wait_ns": int(q[1]), "slices": int(q[2])})
            elif kind == "status":
                kv = {}
                for line in out.split("\n"):
                    if line.startswith(("VmRSS", "RssAnon", "RssFile", "RssShmem", "voluntary_ctxt", "nonvoluntary_ctxt",
                                        "HugetlbPages")):
                        q = line.split()
                        kv[q[0].rstrip(":")] = int(q[1])
                pidfiles[(pid, "status")].add(ts, kv)
        elif cmd == "ps auxwww":
            procs = {}
            for line in out.split("\n")[1:]:
                q = line.split(None, 10)
                if len(q) < 11:
                    continue
                c = q[10][:220]
                c = intern.setdefault(c, c)
                try:
                    procs[int(q[1])] = (int(q[5]), ps_time(q[9]), c)
                except ValueError:
                    pass
            A["ps"].append((ts, procs))
        elif cmd == "cat /proc/*/io":
            procs = {}
            for line in out.split("\n")[1:]:
                q = line.split(None, 8)
                if len(q) < 9:
                    continue
                c = intern.setdefault(q[8], q[8])
                procs[int(q[0])] = (int(q[1]), int(q[2]), int(q[3]), int(q[4]), int(q[5]), int(q[6]), int(q[7]), c)
            A["procio"].append((ts, procs))
        elif cmd == "cat /proc/net/dev":
            devs = {}
            for line in out.split("\n")[2:]:
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                q = rest.split()
                devs[name.strip()] = (int(q[0]), int(q[1]), int(q[2]), int(q[3]), int(q[8]), int(q[9]), int(q[10]), int(q[11]))
            A["netdev"].append((ts, devs))
        elif cmd.startswith("zpool iostat -v"):
            rows = {}
            for line in out.split("\n"):
                q = line.split()
                if len(q) == len(ZIO_COLS) + 1 and q[0] not in ("pool", "capacity") and not q[0].startswith("-"):
                    rows[q[0]] = [0 if x == "-" else int(x) for x in q[1:]]
            A["ziostat"].append((ts, rows, err == b"1"))
        elif cmd.startswith("zpool iostat -w"):
            hist, labels = [], []
            for line in out.split("\n"):
                q = line.split()
                if len(q) == 12 and q[0][0].isdigit():
                    labels.append(q[0])
                    hist.append([int(x) for x in q[1:]])
            if hist:
                A["zhist"].append((ts, np.array(hist, dtype=np.int64), labels))
        elif cmd.startswith("zpool status"):
            rows = {}
            for line in out.split("\n"):
                q = line.split()
                if len(q) >= 6 and q[1] in ("ONLINE", "DEGRADED", "FAULTED", "OFFLINE", "UNAVAIL", "REMOVED"):
                    rows[q[0]] = (q[1], int(q[2]), int(q[3]), int(q[4]), int(q[5]) if q[5].isdigit() else -1)
            scan = [l.strip() for l in out.split("\n") if l.strip().startswith(("scan:", "errors:", "status:"))]
            A["zstatus"].append((ts, rows, scan))
        elif cmd.startswith("smartctl -x "):
            A["smart"][cmd.rsplit("/", 1)[1]].append((ts, smart(out), err == b"1"))

    proc.wait()
    if proc.returncode != 0:
        raise SystemExit("msucut failed with %d" % proc.returncode)

    res = {"B": {k: s.done() for k, s in B.items()}, "A": A, "records": n, "mode": mode, "window": [t_from, t_to],
           "files": files, "init": init_info(msucut, files[0])}
    A["smart"] = dict(A["smart"])
    res["B"]["cpu"] = {"ts": np.array(cpu_ts)}
    for name, rows in cpu_rows.items():
        if len(rows) == len(cpu_ts):
            res["B"]["cpu"][name] = np.array(rows, dtype=np.float64)
    res["B"]["disk"] = {dev: {"ts": np.array(d[0]), "v": np.array(d[1], dtype=np.float64)} for dev, d in disk.items()}
    res["B"]["objset"] = {name: {"dataset": v[0], **v[1].done()} for name, v in objset.items()}
    res["B"]["cgmem"] = {p: s.done() for p, s in cgmem.items()}
    res["B"]["cgcpu"] = {p: s.done() for p, s in cgcpu.items()}
    res["B"]["pid"] = {"%d/%s" % k: s.done() for k, s in pidfiles.items()}
    res["B"]["pidcomm"] = pidcomm
    tts = sorted(tid_rows)
    keys = sorted({k for t in tts for k in tid_rows[t]})
    res["B"]["tid"] = {"ts": np.array([seq_ts[t] for t in tts]), "keys": keys,
                       "v": np.array([[tid_rows[t].get(k, [np.nan] * 3) for k in keys] for t in tts], dtype=np.float64)}
    with open(outpath, "wb") as fh:
        pickle.dump(res, fh, protocol=5)
    print("%s: %d records, %d B samples, %d A samples" % (outpath, n, len(cpu_ts), len(A["ps"]) or len(A["txgs_seen"])))


if __name__ == "__main__":
    main()
