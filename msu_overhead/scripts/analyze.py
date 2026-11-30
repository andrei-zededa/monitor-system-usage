#!/usr/bin/env python3
"""Offline analysis of one node's msuohead run.

usage: analyze.py <node_dir> [--json out.json]

<node_dir> holds samples.jsonl(.gz), phases.tsv, meta.json and index.tsv(.gz)
(the msuindex dump of the msu-collect output file).

Three independent views are produced:

 1. direct attribution   - counters of the dedicated cgroup / the msu-collect
                           process (and reaped children), over whole
                           collection cycles
 2. msu-collect's own    - section durations and output volume taken from the
    record                 timestamps inside the .msu.cbor file
 3. system-wide A/B      - node-level CPU / disk counters in windows where
                           msu-collect runs vs. windows where it is SIGSTOPped
"""
import gzip
import json
import math
import statistics as st
import sys
from bisect import bisect_left, bisect_right
from collections import defaultdict
from pathlib import Path

NS = 1e9


def opn(p: Path):
    if p.exists():
        return open(p, "rt")
    g = Path(str(p) + ".gz")
    return gzip.open(g, "rt")


def mean(v):
    return sum(v) / len(v) if v else float("nan")


def sd(v):
    return st.stdev(v) if len(v) > 1 else 0.0


def pct(v, q):
    if not v:
        return float("nan")
    s = sorted(v)
    i = (len(s) - 1) * q
    lo, hi = int(math.floor(i)), int(math.ceil(i))
    return s[lo] + (s[hi] - s[lo]) * (i - lo)


def kv(text):
    out = {}
    for ln in (text or "").split("\n"):
        f = ln.split()
        if len(f) >= 2:
            try:
                out[f[0]] = int(f[1])
            except ValueError:
                pass
    return out


def kb(s):
    try:
        return int((s or "0").split()[0])
    except (ValueError, IndexError):
        return 0


def pstat_fields(line):
    """utime, stime, cutime, cstime (ticks), threads, rss pages."""
    r = line.rsplit(")", 1)[1].split()
    # r[0] is field 3 (state) -> field N is r[N-3]
    return dict(utime=int(r[11]), stime=int(r[12]), cutime=int(r[13]), cstime=int(r[14]),
                threads=int(r[17]), rss_pages=int(r[21]), minflt=int(r[7]), cminflt=int(r[8]),
                majflt=int(r[9]), cmajflt=int(r[10]))


class Run:
    def __init__(self, d: Path):
        self.d = d
        self.meta = json.load(open(d / "meta.json"))
        self.hz = self.meta.get("clk_tck", 100)
        self.phases = []
        for ln in open(d / "phases.tsv"):
            t, name = ln.rstrip("\n").split("\t")
            self.phases.append((int(t), name))
        self.S = [json.loads(l) for l in opn(d / "samples.jsonl") if l.strip()]
        self.T = [s["t"] for s in self.S]
        cg = self.meta.get("cgroups") or []
        self.cg_cpu = next((c for c in cg if "/cpuacct/" in c), None)
        self.cg_mem = next((c for c in cg if "/memory/" in c), None)
        self.load_index()

    # ---- msu-collect's own record --------------------------------------
    def load_index(self):
        self.sections = []  # dict(kind, seq, t_first, t_last, n, bytes, errs)
        self.init = None
        self.hdr = []
        self.src_err = defaultdict(int)
        self.src_bytes = defaultdict(lambda: [0, 0])
        cur = None
        prev_ts, prev_seq = None, None
        # per command class: wall seconds per A/B pass (summed over the sources of that class in one pass)
        self.src_wall = defaultdict(lambda: defaultdict(float))  # (sec, class) -> seq -> seconds
        self.src_out = defaultdict(lambda: defaultdict(int))     # (sec, class) -> seq -> bytes
        for ln in opn(self.d / "index.tsv"):
            f = ln.rstrip("\n").split("\t")
            if f[0] == "H":
                self.hdr.append(dict(ts=int(f[1]), segment=int(f[2]), interval_ns=int(f[3]),
                                     flush_n=int(f[4]), cmdline=f[5]))
                continue
            ts, seq, sec, nb, err, cmd = int(f[1]), int(f[2]), f[3], int(f[4]), int(f[5]), f[6]
            key = (sec, seq)
            if cur is None or cur["key"] != key:
                cur = dict(key=key, kind=sec, seq=seq, t_first=ts, t_last=ts, n=0, bytes=0, errs=0)
                if sec == "init":
                    if self.init is None:
                        self.init = cur
                    else:  # replay after rotation: ignore
                        cur = dict(cur)
                else:
                    self.sections.append(cur)
            cur["t_last"] = max(cur["t_last"], ts)
            cur["n"] += 1
            cur["bytes"] += nb
            cur["errs"] += err
            if sec != "init":
                # normalise per-pid / per-interface / per-cgroup names for the breakdown
                cls = (sec, classify(cmd))
                self.src_bytes[cls][0] += 1
                self.src_bytes[cls][1] += nb
                if err:
                    self.src_err[cls] += 1
                # a sample's timestamp is taken when its source has been collected, so the
                # gap to the previous sample of the same pass is the time that source took
                if prev_ts is not None and prev_seq == seq and 0 <= ts - prev_ts < 60 * 10**9:
                    self.src_wall[cls][seq] += (ts - prev_ts) / NS
                self.src_out[cls][seq] += nb
            prev_ts, prev_seq = (ts, seq) if sec != "init" else (None, None)
        self.interval_ns = self.hdr[0]["interval_ns"] if self.hdr else 10 * 10**9

    # ---- sample helpers --------------------------------------------------
    def at(self, t):
        """index of the last sample with T <= t"""
        i = bisect_right(self.T, t) - 1
        return max(i, 0)

    def window(self, name):
        for i, (t, n) in enumerate(self.phases):
            if n == name:
                t1 = self.phases[i + 1][0] if i + 1 < len(self.phases) else self.T[-1]
                return t, t1
        return None

    def cpu_ns(self, i):
        s = self.S[i]
        c = (s.get("cg") or {}).get(self.cg_cpu or "", {})
        v = c.get("cpuacct.usage")
        return int(v) if v else None

    def cpu_ns_split(self, i):
        c = (self.S[i].get("cg") or {}).get(self.cg_cpu or "", {})
        u, k = c.get("cpuacct.usage_user"), c.get("cpuacct.usage_sys")
        return (int(u) if u else None, int(k) if k else None)

    def proc(self, i):
        s = self.S[i]
        if not s.get("pstat"):
            return None
        p = pstat_fields(s["pstat"])
        p.update(s.get("pio") or {})
        return p

    def sysrow(self, i):
        s = self.S[i]
        r = {}
        for ln in s["stat"]:
            f = ln.split()
            if f[0].startswith("cpu"):
                r[f[0]] = list(map(int, f[1:]))
            else:
                r[f[0]] = int(f[1])
        for ln in s["disk"]:
            f = ln.split()
            r["disk:" + f[2]] = list(map(int, f[3:]))
        for k, v in (s.get("psi") or {}).items():
            for ln in v.split("\n"):
                f = ln.split()
                if f:
                    r["psi:%s:%s" % (k, f[0])] = int(f[-1].split("=")[1])
        r["vm"] = s.get("vm") or {}
        return r


def classify(cmd):
    import re
    c = cmd
    c = re.sub(r"/proc/\d+/task/\d+/", "/proc/<qemu>/task/<tid>/", c)
    c = re.sub(r"/proc/\d+/", "/proc/<pid>/", c)
    c = re.sub(r"^cat /sys/fs/cgroup/.*/([^/]+)$", r"cat /sys/fs/cgroup/**/\1", c)
    c = re.sub(r"^(cat /proc/spl/kstat/zfs/[^/]+/objset)-0x[0-9a-f]+$", r"\1-*", c)
    c = re.sub(r"^cat /sys/class/net/[^/]+/statistics/.*", "cat /sys/class/net/<if>/statistics/*", c)
    c = re.sub(r"^cat /sys/class/net/[^/]+/queues/.*", "cat /sys/class/net/<if>/queues/**", c)
    c = re.sub(r"^(ip -d -s addr show|ethtool -[a-zA-Z]|ethtool --phy-statistics|tc -s qdisc show dev|tc -s class show dev) .*",
               r"\1 <if>", c)
    return c


def phys_disks(a, b):
    """diskstats keys of the node's physical disks: the virtio / SCSI-less whole disks vd*, nvme*, or
    failing that every whole disk. Excludes sd* when vd* exist (on these nodes sd* are the iSCSI
    disks of Longhorn volumes, whose data lands on the vd* disks again) and zvols (zd*)."""
    whole = [k for k in a if k.startswith("disk:") and k in b and k[5:].isalpha()]
    vd = [k for k in whole if k[5:].startswith("vd")]
    return sorted(vd or whole)


def busy(a, b, key="cpu"):
    """busy fraction (0..ncpu-normalised) and iowait fraction between two /proc/stat rows"""
    da = [y - x for x, y in zip(a[key], b[key])]
    tot = sum(da[:8])
    if tot <= 0:
        return float("nan"), float("nan"), float("nan"), float("nan")
    idle, iow = da[3], da[4]
    return (tot - idle - iow) / tot, iow / tot, (da[0] + da[1]) / tot, (da[2] + da[5] + da[6]) / tot


def analyze(d: Path):
    R = Run(d)
    out = {"node_dir": str(d), "hostname": R.meta.get("hostname"), "msu_args": R.meta.get("msu_args")}
    S, T = R.S, R.T
    ival = R.interval_ns

    # ------------------------------------------------------------ timeline
    t_start = R.window("init")[0]
    init_end = R.init["t_last"] if R.init else None
    first_loop = min((s["t_first"] for s in R.sections), default=None)
    out["timeline"] = dict(
        msu_start=t_start / NS,
        init_wall_s=(init_end - t_start) / NS if init_end else None,
        init_samples=R.init["n"] if R.init else 0, init_out_bytes=R.init["bytes"] if R.init else 0,
        first_loop_sample_after_start_s=(first_loop - t_start) / NS if first_loop else None,
        phases=[(n, (t - R.phases[0][0]) / NS) for t, n in R.phases])

    # ------------------------------------------------------- init section
    if init_end:
        i0, i1 = R.at(t_start - 1), R.at(init_end) + 1
        i1 = min(i1, len(S) - 1)
        ini = dict(wall_s=(init_end - t_start) / NS)
        if R.cpu_ns(i1) is not None:
            c0 = R.cpu_ns(i0) or 0
            ini["cpu_s"] = (R.cpu_ns(i1) - c0) / NS
            u0, k0 = R.cpu_ns_split(i0)
            u1, k1 = R.cpu_ns_split(i1)
            ini["cpu_user_s"], ini["cpu_sys_s"] = ((u1 or 0) - (u0 or 0)) / NS, ((k1 or 0) - (k0 or 0)) / NS
        p1 = R.proc(i1)
        if p1:
            for k in ("rchar", "wchar", "read_bytes", "write_bytes", "syscr", "syscw", "cancelled_write_bytes"):
                ini[k] = p1.get(k)
            ini["proc_tree_cpu_s"] = (p1["utime"] + p1["stime"] + p1["cutime"] + p1["cstime"]) / R.hz
        a, b = R.sysrow(i0), R.sysrow(i1)
        dks = phys_disks(a, b)
        if dks:
            ini["disk"] = "+".join(k[5:] for k in dks)
            ini["disk_write_MB"] = ini["disk_write_ios"] = ini["disk_busy_frac"] = 0
            for dk in dks:
                dd = [y - x for x, y in zip(a[dk], b[dk])]
                ini["disk_write_MB"] += dd[6] * 512 / 1e6
                ini["disk_write_ios"] += dd[4]
                ini["disk_busy_frac"] = max(ini["disk_busy_frac"], dd[9] / 1000 / ((T[i1] - T[i0]) / NS))
        # memory during init: per-sample watermark of the dedicated cgroup
        peak, peak_t, shm_peak = 0, None, 0
        fs_root = []
        kids_seen = defaultdict(int)
        for i in range(i0, i1 + 1):
            m = (S[i].get("cg") or {}).get(R.cg_mem or "", {})
            v = int(m.get("memory.max_usage_in_bytes") or 0)
            if v > peak:
                peak, peak_t = v, (T[i] - t_start) / NS
            ms = kv(m.get("memory.stat"))
            shm_peak = max(shm_peak, ms.get("shmem", 0))
            if "/" in (S[i].get("fs") or {}):
                fs_root.append(S[i]["fs"]["/"])
            for k in S[i].get("kids") or []:
                kids_seen[k["comm"]] = max(kids_seen[k["comm"]], k["rss_kb"])
        ini["cgroup_mem_peak_MB"] = peak / 1e6
        ini["cgroup_mem_peak_at_s"] = peak_t
        ini["cgroup_shmem_peak_MB"] = shm_peak / 1e6
        if fs_root:
            ini["rootfs_tmpfs_used_before_MB"] = fs_root[0] / 1e6
            ini["rootfs_tmpfs_used_peak_MB"] = max(fs_root) / 1e6
            ini["rootfs_tmpfs_used_after_MB"] = fs_root[-1] / 1e6
        ini["children_peak_rss_kb"] = dict(sorted(kids_seen.items(), key=lambda x: -x[1]))
        out["init"] = ini

    # ----------------------------------------- steady state: whole cycles
    # A "cycle" starts at an A section (seq % 3 == 0) and ends at the next one.
    # Cycles that overlap an off window, the init section or a stop/cont edge
    # are dropped: a cycle is kept only if its wall length is ~3 intervals.
    secs = R.sections
    # a merged list of collection bursts: [(seq, t_first, t_last, has_A, bytes, n, errs)]
    bursts = []
    for s_ in secs:
        if bursts and bursts[-1]["seq"] == s_["seq"]:
            b = bursts[-1]
            b["t_last"] = s_["t_last"]
            b[s_["kind"]] = s_
        else:
            bursts.append({"seq": s_["seq"], "t_first": s_["t_first"], "t_last": s_["t_last"], s_["kind"]: s_})

    def idle_idx(k):
        """a sample taken in the idle gap after burst k (0.5..~9 s after its end)"""
        t_end = bursts[k]["t_last"]
        t_next = bursts[k + 1]["t_first"] if k + 1 < len(bursts) else t_end + ival
        i = bisect_right(T, t_end + int(0.3 * NS))
        if i < len(T) and T[i] < t_next - int(0.3 * NS):
            return i
        return None

    def delta(i0, i1):
        # CPU is taken from the process tree (msu-collect + every child it reaped): commands
        # started through "eve exec" move themselves to the root cgroups, so the dedicated
        # cgroup only sees part of them. The cgroup figure is kept as cg_cpu_s.
        r = {}
        c0, c1 = R.cpu_ns(i0), R.cpu_ns(i1)
        if c0 is not None and c1 is not None:
            r["cg_cpu_s"] = (c1 - c0) / NS
            # The user/system split is only taken from the cgroup: per process the kernel
            # books the whole runtime of a task that never saw a timer tick as user time,
            # which is the case for most of the few-millisecond commands forked here.
            (u0, k0), (u1, k1) = R.cpu_ns_split(i0), R.cpu_ns_split(i1)
            if None not in (u0, k0, u1, k1):
                r["cpu_user_s"], r["cpu_sys_s"] = (u1 - u0) / NS, (k1 - k0) / NS
        p0, p1 = R.proc(i0), R.proc(i1)
        if p0 and p1:
            r["self_cpu_s"] = (p1["utime"] + p1["stime"] - p0["utime"] - p0["stime"]) / R.hz
            r["child_cpu_s"] = (p1["cutime"] + p1["cstime"] - p0["cutime"] - p0["cstime"]) / R.hz
            r["cpu_s"] = r["self_cpu_s"] + r["child_cpu_s"]
            for k in ("rchar", "wchar", "read_bytes", "write_bytes", "syscr", "syscw"):
                if k in p0 and k in p1:
                    r[k] = p1[k] - p0[k]
            r["minflt"] = p1["minflt"] + p1["cminflt"] - p0["minflt"] - p0["cminflt"]
        f0 = sum((S[i0].get("files") or {}).values())
        f1 = sum((S[i1].get("files") or {}).values())
        r["file_growth"] = f1 - f0
        return r

    # per-burst cost (between consecutive idle-gap samples)
    per = {"A+B": [], "B": []}
    dur = {"A": [], "B_only": [], "B_after_A": []}
    outb = {"A": [], "B": []}
    nsrc = {"A": [], "B": []}
    for k in range(1, len(bursts)):
        b, pb = bursts[k], bursts[k - 1]
        gap = b["t_first"] - pb["t_last"]
        if not (0.8 * ival < gap < 1.6 * ival):
            continue  # first burst after init / after a SIGSTOP window
        i0, i1 = idle_idx(k - 1), idle_idx(k)
        if i0 is None or i1 is None:
            continue
        if S[i0]["phase"].startswith("off") or S[i1]["phase"].startswith("off"):
            continue
        if S[i0]["phase"] != S[i1]["phase"]:
            continue  # burst straddles a phase edge (e.g. SIGSTOP landed in the middle of it)
        dlt = delta(i0, i1)
        start = pb["t_last"] + ival  # when the sleep ended
        dlt["wall_s"] = (b["t_last"] - start) / NS
        dlt["seq"] = b["seq"]
        dlt["t"] = (b["t_first"] - t_start) / NS
        if "A" in b:
            per["A+B"].append(dlt)
            dur["A"].append((b["A"]["t_last"] - start) / NS)
            if "B" in b:
                dur["B_after_A"].append((b["B"]["t_last"] - b["A"]["t_last"]) / NS)
        else:
            per["B"].append(dlt)
            dur["B_only"].append(dlt["wall_s"])
        for kind in ("A", "B"):
            if kind in b:
                outb[kind].append(b[kind]["bytes"])
                nsrc[kind].append(b[kind]["n"])

    def summarize(rows, keys):
        r = {"n": len(rows)}
        for k in keys:
            v = [x[k] for x in rows if k in x]
            if v:
                r[k] = dict(mean=mean(v), sd=sd(v), p50=pct(v, .5), p95=pct(v, .95), max=max(v), min=min(v))
        return r

    keys = ["wall_s", "cpu_s", "cg_cpu_s", "cpu_user_s", "cpu_sys_s", "self_cpu_s", "child_cpu_s", "rchar", "wchar",
            "read_bytes", "write_bytes", "syscr", "syscw", "file_growth", "minflt"]
    out["per_burst"] = {k: summarize(v, keys) for k, v in per.items()}
    out["section_wall_s"] = {k: dict(n=len(v), mean=mean(v), p50=pct(v, .5), p95=pct(v, .95), max=max(v) if v else None)
                             for k, v in dur.items()}
    out["section_out_bytes"] = {k: dict(n=len(v), mean=mean(v), max=max(v) if v else None) for k, v in outb.items()}
    out["section_sources"] = {k: dict(mean=mean(v), min=min(v) if v else None, max=max(v) if v else None)
                              for k, v in nsrc.items()}

    # steady-state rate: per 3-interval cycle = 1 (A+B) + 2 B, plus the 3 sleeps
    ab, bo = out["per_burst"]["A+B"], out["per_burst"]["B"]
    if ab["n"] and bo["n"]:
        cyc = {}
        cyc_wall = 3 * ival / NS + ab["wall_s"]["mean"] + 2 * bo["wall_s"]["mean"]
        cyc["cycle_wall_s"] = cyc_wall
        for k in keys[1:]:
            if k in ab and k in bo:
                tot = ab[k]["mean"] + 2 * bo[k]["mean"]
                cyc[k + "_per_cycle"] = tot
                cyc[k + "_per_s"] = tot / cyc_wall
        if "cpu_s_per_s" in cyc:
            cyc["cpu_pct_of_one_core"] = 100 * cyc["cpu_s_per_s"]
            cyc["A_only_cpu_s"] = ab["cpu_s"]["mean"] - bo["cpu_s"]["mean"]
            cyc["B_cpu_s"] = bo["cpu_s"]["mean"]
        # exact, flush-independent output volume: bytes of sample payload per section
        # as recorded in the .msu.cbor file (CBOR framing adds ~20 B per sample)
        if outb["A"] and outb["B"]:
            per_cycle = mean(outb["A"]) + 3 * mean(outb["B"]) + 20 * (mean(nsrc["A"]) + 3 * mean(nsrc["B"]))
            cyc["record_bytes_per_cycle"] = per_cycle
            cyc["record_bytes_per_s"] = per_cycle / cyc_wall
        out["steady"] = cyc

    # cross-check: plain end-to-end rate over every 'on' window (no cycle logic)
    onw = []
    for t, n in R.phases:
        if n.startswith("on"):
            w0, w1 = R.window(n)
            i0, i1 = R.at(w0 + int(1.5 * ival)), R.at(w1 - int(0.5 * NS))
            if i1 > i0 and R.proc(i0) and R.proc(i1):
                dlt = delta(i0, i1)
                el = (T[i1] - T[i0]) / NS
                onw.append(dict(win=n, elapsed_s=el, cpu_pct=100 * dlt["cpu_s"] / el,
                                wchar_per_s=dlt.get("wchar", 0) / el, write_bytes_per_s=dlt.get("write_bytes", 0) / el,
                                file_growth_per_s=dlt["file_growth"] / el, rchar_per_s=dlt.get("rchar", 0) / el))
    out["on_windows_direct"] = onw

    # ------------------------------------------------------------- memory
    mem = defaultdict(list)
    kids_steady = defaultdict(int)
    for i, s in enumerate(S):
        if not s.get("pstatus") or T[i] < (init_end or t_start) + 5 * NS:
            continue
        ps = s["pstatus"]
        if not ps.get("State", "").startswith(("S", "R", "D", "T")):
            continue
        mem["t"].append((T[i] - t_start) / NS)
        for k in ("VmRSS", "RssAnon", "RssFile", "VmHWM", "VmSize", "VmData", "VmSwap"):
            mem[k].append(kb(ps.get(k)))
        mem["threads"].append(int(ps.get("Threads", "0") or 0))
        m = (s.get("cg") or {}).get(R.cg_mem or "", {})
        ms = kv(m.get("memory.stat"))
        mem["cg_usage"].append(int(m.get("memory.usage_in_bytes") or 0))
        mem["cg_peak_1s"].append(int(m.get("memory.max_usage_in_bytes") or 0))
        mem["cg_kmem"].append(int(m.get("memory.kmem.usage_in_bytes") or 0))
        for k in ("rss", "cache", "shmem", "mapped_file"):
            mem["cg_" + k].append(ms.get(k, 0))
        mem["kids_rss_kb"].append(sum(k["rss_kb"] for k in s.get("kids") or []))
        for k in s.get("kids") or []:
            kids_steady[k["comm"]] = max(kids_steady[k["comm"]], k["rss_kb"])
        if s.get("psmaps"):
            mem["pss_kb"].append(s["psmaps"].get("Pss", 0))
            mem["pss_anon_kb"].append(s["psmaps"].get("Pss_Anon", 0))
    M = {}
    if mem["VmRSS"]:
        def desc(v, scale=1.0):
            return dict(min=min(v) * scale, p50=pct(v, .5) * scale, p95=pct(v, .95) * scale, max=max(v) * scale,
                        first=v[0] * scale, last=v[-1] * scale)
        for k in ("VmRSS", "RssAnon", "RssFile", "VmHWM", "VmData"):
            M[k + "_MB"] = desc(mem[k], 1 / 1024)
        M["VmSize_MB"] = desc(mem["VmSize"], 1 / 1024)
        M["VmSwap_kB_max"] = max(mem["VmSwap"])
        M["threads"] = desc(mem["threads"])
        if mem["pss_kb"]:
            M["Pss_MB"] = desc(mem["pss_kb"], 1 / 1024)
        for k in ("cg_usage", "cg_rss", "cg_cache", "cg_shmem", "cg_kmem"):
            M[k + "_MB"] = desc(mem[k], 1e-6)
        # transient peak of (anon+kernel) memory of the whole tree per sampling period:
        # watermark of total usage minus the page cache + shmem that is merely parked there.
        tr = [p - c - s_ for p, c, s_ in zip(mem["cg_peak_1s"], mem["cg_cache"], mem["cg_shmem"])]
        M["cg_noncache_peak_MB"] = desc(tr, 1e-6)
        M["kids_rss_MB_max_seen"] = max(mem["kids_rss_kb"]) / 1024
        M["kids_peak_rss_kb"] = dict(sorted(kids_steady.items(), key=lambda x: -x[1]))
        # trend of anonymous RSS over the steady period (least squares, kB/hour)
        x, y = mem["t"], mem["RssAnon"]
        n = len(x)
        mx, my = mean(x), mean(y)
        sxx = sum((a - mx) ** 2 for a in x)
        M["RssAnon_slope_kB_per_hour"] = (sum((a - mx) * (b - my) for a, b in zip(x, y)) / sxx * 3600) if sxx else 0
        M["observed_span_s"] = x[-1] - x[0]
    out["memory"] = M

    # --------------------------------------------- system-wide A/B windows
    wins = []
    for t, n in R.phases:
        if n in ("pre", "done"):
            continue
        w0, w1 = R.window(n)
        if n == "init":
            if not init_end:
                continue
            # the part of the init phase after the init section = steady 'on0'
            segs = [("init", w0, init_end), ("on0", init_end + 2 * ival, w1)]
        elif n.startswith("on"):
            segs = [(n, w0 + ival, w1)]  # skip the catch-up burst right after SIGCONT
        else:
            segs = [(n, w0 + 2 * NS, w1)]
        for name, a, b in segs:
            i0, i1 = R.at(a), R.at(b - int(0.2 * NS))
            if i1 <= i0:
                continue
            ra, rb = R.sysrow(i0), R.sysrow(i1)
            el = (T[i1] - T[i0]) / NS
            w = dict(win=name, elapsed_s=el)
            w["cpu_busy_pct_all"], w["cpu_iowait_pct_all"], w["cpu_user_pct_all"], w["cpu_sys_pct_all"] = \
                [100 * x for x in busy(ra, rb, "cpu")]
            w["cpu0_busy_pct"], w["cpu0_iowait_pct"], w["cpu0_user_pct"], w["cpu0_sys_pct"] = \
                [100 * x for x in busy(ra, rb, "cpu0")]
            ncpu = len([k for k in ra if k.startswith("cpu") and k != "cpu"])
            w["cpu_busy_cores"] = w["cpu_busy_pct_all"] / 100 * ncpu
            w["cpu_other_busy_cores"] = w["cpu_busy_cores"] - w["cpu0_busy_pct"] / 100
            w["ctxt_per_s"] = (rb["ctxt"] - ra["ctxt"]) / el
            w["forks_per_s"] = (rb["processes"] - ra["processes"]) / el
            w["phys_write_MBps"] = w["phys_write_iops"] = w["phys_read_MBps"] = w["phys_util_pct"] = 0.0
            for dk in [k for k in ra if k.startswith("disk:") and k[5:].isalpha() and k in rb]:
                dd = [y - x for x, y in zip(ra[dk], rb[dk])]
                nm = dk[5:]
                w[nm + "_write_MBps"] = dd[6] * 512 / 1e6 / el
                w[nm + "_write_iops"] = dd[4] / el
                w[nm + "_read_MBps"] = dd[2] * 512 / 1e6 / el
                w[nm + "_util_pct"] = dd[9] / 10 / el
                if len(dd) > 16:
                    w[nm + "_flush_per_s"] = dd[15] / el
                if dk in phys_disks(ra, rb):
                    # all physical disks of the node together; for a mirror this is the
                    # physical write volume, twice the logical one
                    w["phys_write_MBps"] += w[nm + "_write_MBps"]
                    w["phys_write_iops"] += w[nm + "_write_iops"]
                    w["phys_read_MBps"] += w[nm + "_read_MBps"]
                    w["phys_util_pct"] = max(w["phys_util_pct"], w[nm + "_util_pct"])
            for k in ("psi:cpu:some", "psi:io:some", "psi:io:full", "psi:memory:some"):
                if k in ra and k in rb:
                    w[k.replace(":", "_") + "_pct"] = (rb[k] - ra[k]) / 1e6 / el * 100
            for k in ("pgpgout", "nr_dirtied", "nr_written", "pgfault"):
                if k in ra["vm"] and k in rb["vm"]:
                    w["vm_" + k + "_per_s"] = (rb["vm"][k] - ra["vm"][k]) / el
            wins.append(w)
    out["windows"] = wins

    def grp(pred):
        return [w for w in wins if pred(w["win"])]
    on = grp(lambda n: n.startswith("on") and n != "on0")
    off = grp(lambda n: n.startswith("off"))
    base = grp(lambda n: n == "base")
    ab_keys = [k for k in (wins[0].keys() if wins else []) if k not in ("win", "elapsed_s")]
    AB = {}
    for k in ab_keys:
        a = [w[k] for w in on if k in w and not math.isnan(w[k])]
        b = [w[k] for w in off if k in w and not math.isnan(w[k])]
        if a and b:
            # paired: each off window against the mean of its two neighbouring on windows
            paired = []
            for j, wo in enumerate(off):
                nb = [w[k] for w in on if w["win"] in ("on%d" % (j + 1), "on%d" % (j + 2)) and k in w]
                if nb and k in wo:
                    paired.append(mean(nb) - wo[k])
            AB[k] = dict(on_mean=mean(a), off_mean=mean(b), diff=mean(a) - mean(b), on=a, off=b,
                         paired_diff_mean=mean(paired) if paired else None,
                         paired_diff_sd=sd(paired) if paired else None,
                         base=(base[0].get(k) if base else None))
    out["ab"] = AB

    # ------------------------------- where the A pass spends its wall time
    kept_A = set(d_["seq"] for d_ in per["A+B"])
    nA = max(1, len(kept_A))
    cls_rows = []
    for (sec, cls), by_seq in R.src_wall.items():
        if sec != "A":
            continue
        w = [v for q, v in by_seq.items() if q in kept_A]
        ob = [v for q, v in R.src_out[(sec, cls)].items() if q in kept_A]
        if w:
            cls_rows.append(dict(cmd=cls, wall_s_per_pass=sum(w) / nA, wall_p95=pct(w, .95), wall_max=max(w),
                                 out_bytes_per_pass=sum(ob) / nA, k3s=cls.startswith(("kubectl ", "etcdctl "))))
    cls_rows.sort(key=lambda r: -r["wall_s_per_pass"])
    out["a_pass_time_top"] = cls_rows[:12]

    # the same per B pass (every interval), over all B passes of the kept bursts
    kept_B = set(d_["seq"] for d_ in per["B"]) | kept_A
    nB = max(1, len(kept_B))
    b_rows = []
    for (sec, cls), by_seq in R.src_wall.items():
        if sec != "B":
            continue
        w = [v for q, v in by_seq.items() if q in kept_B]
        ob = [v for q, v in R.src_out[(sec, cls)].items() if q in kept_B]
        b_rows.append(dict(cmd=cls, wall_s_per_pass=sum(w) / nB, out_bytes_per_pass=sum(ob) / nB))
    b_rows.sort(key=lambda r: -r["wall_s_per_pass"])
    out["b_pass_time_top"] = b_rows[:10]

    # what the QEMU, ZFS and per-process I/O sources add, per pass
    def grp_of(sec, cmd):
        if cmd.startswith("zpool ") or cmd.startswith("cat /proc/spl/kstat/zfs/"):
            return "zfs (%s)" % sec
        if cmd == "cat /proc/*/io":
            return "per-process io (A)"
        if cmd.startswith("cat /proc/<pid>/") or cmd.startswith("cat /proc/<qemu>/task/"):
            return "qemu (%s)" % sec
        return None
    groups = defaultdict(lambda: dict(wall_s_per_pass=0.0, out_bytes_per_pass=0.0, classes=0))
    for sec, rows in (("A", cls_rows), ("B", b_rows)):
        for r in rows:
            g = grp_of(sec, r["cmd"])
            if g:
                groups[g]["wall_s_per_pass"] += r["wall_s_per_pass"]
                groups[g]["out_bytes_per_pass"] += r["out_bytes_per_pass"]
                groups[g]["classes"] += 1
    out["source_groups"] = dict(groups)
    out["pass_totals"] = dict(
        A_wall_s=sum(r["wall_s_per_pass"] for r in cls_rows), A_bytes=sum(r["out_bytes_per_pass"] for r in cls_rows),
        B_wall_s=sum(r["wall_s_per_pass"] for r in b_rows), B_bytes=sum(r["out_bytes_per_pass"] for r in b_rows))
    k3 = [r for r in cls_rows if r["k3s"]]
    if k3:
        out["k3s"] = dict(commands=k3, wall_s_per_pass=sum(r["wall_s_per_pass"] for r in k3),
                          out_bytes_per_pass=sum(r["out_bytes_per_pass"] for r in k3),
                          errors=sum(n for (sec, c), n in R.src_err.items() if c.startswith(("kubectl ", "etcdctl "))))

    # --------------------------- peak RSS of forked commands (fast poll)
    hw = defaultdict(int)
    for i, s_ in enumerate(S):
        if T[i] < (init_end or t_start) + 5 * NS:
            continue
        for k, v in (s_.get("kids_hwm") or {}).items():
            hw[k] = max(hw[k], v)
    out["kids_hwm_kb"] = dict(sorted(hw.items(), key=lambda x: -x[1]))

    # ------------------------------------------------ output composition
    comp = sorted(((v[1], v[0], k) for k, v in R.src_bytes.items()), reverse=True)
    tot = sum(c[0] for c in comp) or 1
    out["output_top"] = [dict(section=k[0], cmd=k[1], samples=n, bytes=b, share_pct=100 * b / tot) for b, n, k in comp[:14]]
    out["output_errors"] = sorted(((n, k[0], k[1]) for k, n in R.src_err.items()), reverse=True)[:12]
    out["records"] = dict(bursts=len(bursts), A=sum(1 for b in bursts if "A" in b),
                          headers=len(R.hdr), cmdline=R.hdr[0]["cmdline"] if R.hdr else None)
    last = S[-1]
    out["final"] = dict(files=last.get("files"), fs=last.get("fs"),
                        run_span_s=(T[-1] - t_start) / NS)
    return out


def fmt(o):
    L = []
    P = L.append
    P("=" * 78)
    P("node %s   (%s)" % (o["hostname"], o["node_dir"]))
    P("msu-collect: %s" % " ".join(o["msu_args"]))
    tl = o["timeline"]
    P("init section wall time: %.1f s (%d samples, %.0f kB raw output)" % (
        tl["init_wall_s"] or float("nan"), tl["init_samples"], tl["init_out_bytes"] / 1e3))
    if "init" in o:
        i = o["init"]
        P("\n-- one-time init section " + "-" * 40)
        P("  CPU: %.2f s (user %.2f / sys %.2f)   proc-tree ticks: %.2f s" % (
            i.get("cpu_s", float("nan")), i.get("cpu_user_s", float("nan")), i.get("cpu_sys_s", float("nan")),
            i.get("proc_tree_cpu_s", float("nan"))))
        P("  process I/O: wchar %.1f MB, write_bytes %.1f MB, rchar %.1f MB, read_bytes %.1f MB, cancelled %.1f MB" % (
            (i.get("wchar") or 0) / 1e6, (i.get("write_bytes") or 0) / 1e6, (i.get("rchar") or 0) / 1e6,
            (i.get("read_bytes") or 0) / 1e6, (i.get("cancelled_write_bytes") or 0) / 1e6))
        if "disk" in i:
            P("  whole node %s during init: %.0f MB written in %d write I/Os, device busy %.0f%% of the time" % (
                i["disk"], i["disk_write_MB"], i["disk_write_ios"], 100 * i["disk_busy_frac"]))
        P("  cgroup memory peak %.0f MB at +%.0f s (tmpfs/shmem part peak %.0f MB)" % (
            i["cgroup_mem_peak_MB"], i["cgroup_mem_peak_at_s"] or 0, i["cgroup_shmem_peak_MB"]))
        if "rootfs_tmpfs_used_before_MB" in i:
            P("  debug-container rootfs (tmpfs upper) used: %.1f -> peak %.1f -> %.1f MB" % (
                i["rootfs_tmpfs_used_before_MB"], i["rootfs_tmpfs_used_peak_MB"], i["rootfs_tmpfs_used_after_MB"]))
        P("  children seen (peak RSS kB): %s" % i["children_peak_rss_kb"])
    P("\n-- steady state, direct attribution (dedicated cgroup + /proc/<pid>) " + "-" * 6)
    for k in ("A+B", "B"):
        b = o["per_burst"][k]
        if not b["n"]:
            continue
        g = lambda key, f=1.0: ("%.3f" % (b[key]["mean"] * f)) if key in b else "n/a"
        P("  %-3s burst (n=%d): wall %s s (p95 %.3f) | cpu %s s (self %s, children %s) | of which inside the cgroup %s s (user %s, sys %s)" % (
            k, b["n"], g("wall_s"), b["wall_s"]["p95"], g("cpu_s"), g("self_cpu_s"), g("child_cpu_s"),
            g("cg_cpu_s"), g("cpu_user_s"), g("cpu_sys_s")))
        P("      wchar %s kB, write_bytes %s kB, file +%s kB | rchar %s kB, syscr %s, syscw %s" % (
            g("wchar", 1e-3), g("write_bytes", 1e-3), g("file_growth", 1e-3), g("rchar", 1e-3),
            g("syscr"), g("syscw")))
    sw, so, ss = o["section_wall_s"], o["section_out_bytes"], o["section_sources"]
    P("  sections: A wall p50 %.2f s / p95 %.2f s / max %.2f s, %d sources, %.0f kB raw;  B wall p50 %.3f s / max %.3f s, %d sources, %.0f kB raw" % (
        sw["A"]["p50"], sw["A"]["p95"], sw["A"]["max"] or 0, ss["A"]["mean"], so["A"]["mean"] / 1e3,
        sw["B_only"]["p50"], sw["B_only"]["max"] or 0, ss["B"]["mean"], so["B"]["mean"] / 1e3))
    if "steady" in o:
        c = o["steady"]
        P("  => per %.1f s cycle (1 A + 3 B): CPU %.3f s = %.2f%% of one core (A alone %.3f s, each B %.3f s)" % (
            c["cycle_wall_s"], c["cpu_s_per_cycle"], c["cpu_pct_of_one_core"], c["A_only_cpu_s"], c["B_cpu_s"]))
        rb = c.get("record_bytes_per_s", c["file_growth_per_s"])
        P("     output volume %.1f kB/s = %.1f MB/h = %.2f GB/day (from records; file-size delta %.1f kB/s, write_bytes %.1f kB/s);  /proc+pipe reads %.1f kB/s" % (
            rb / 1e3, rb * 3600 / 1e6, rb * 86400 / 1e9, c["file_growth_per_s"] / 1e3,
            c.get("write_bytes_per_s", 0) / 1e3, c.get("rchar_per_s", 0) / 1e3))
    for w in o["on_windows_direct"]:
        P("     [%s, %.0f s] cpu %.2f%% of a core, file +%.1f kB/s, write_bytes %.1f kB/s" % (
            w["win"], w["elapsed_s"], w["cpu_pct"], w["file_growth_per_s"] / 1e3, w["write_bytes_per_s"] / 1e3))
    if o.get("a_pass_time_top"):
        P("  where an A pass spends its wall time (per pass):")
        for r in o["a_pass_time_top"][:8]:
            P("    %6.3f s  %7.1f kB  %s" % (r["wall_s_per_pass"], r["out_bytes_per_pass"] / 1e3, r["cmd"][:90]))
    if o.get("source_groups"):
        pt = o["pass_totals"]
        P("  QEMU / ZFS / per-process I/O sources, per pass (wall time measured between samples):")
        for g, v in sorted(o["source_groups"].items()):
            sec = "A" if g.endswith("(A)") else "B"
            P("    %-20s %7.1f ms of %7.1f ms   %7.1f kB of %7.1f kB" % (
                g, v["wall_s_per_pass"] * 1e3, pt[sec + "_wall_s"] * 1e3, v["out_bytes_per_pass"] / 1e3, pt[sec + "_bytes"] / 1e3))
    if o.get("b_pass_time_top"):
        P("  where a B pass spends its wall time (per pass):")
        for r in o["b_pass_time_top"][:6]:
            P("    %7.2f ms  %7.1f kB  %s" % (r["wall_s_per_pass"] * 1e3, r["out_bytes_per_pass"] / 1e3, r["cmd"][:90]))
    if o.get("k3s"):
        k = o["k3s"]
        P("\n-- -k3s sources " + "-" * 51)
        P("  per A pass: %.2f s wall, %.1f kB of output, %d failed samples in total" % (
            k["wall_s_per_pass"], k["out_bytes_per_pass"] / 1e3, k["errors"]))
        for r in k["commands"]:
            P("    %6.3f s (p95 %.3f, max %.3f)  %7.1f kB  %s" % (
                r["wall_s_per_pass"], r["wall_p95"], r["wall_max"], r["out_bytes_per_pass"] / 1e3, r["cmd"][:78]))
    m = o["memory"]
    if m:
        P("\n-- memory (after init) " + "-" * 44)
        for k in ("VmRSS_MB", "RssAnon_MB", "RssFile_MB", "Pss_MB", "VmHWM_MB", "VmSize_MB"):
            if k in m:
                d = m[k]
                P("  %-12s min %.1f  p50 %.1f  p95 %.1f  max %.1f  (first %.1f -> last %.1f)" % (
                    k, d["min"], d["p50"], d["p95"], d["max"], d["first"], d["last"]))
        P("  RssAnon trend: %+.0f kB/hour over %.0f s; threads %d..%d; swap max %d kB" % (
            m["RssAnon_slope_kB_per_hour"], m["observed_span_s"], m["threads"]["min"], m["threads"]["max"], m["VmSwap_kB_max"]))
        P("  cgroup (process tree): rss p50 %.1f / max %.1f MB; kmem p50 %.1f MB; page cache %.1f -> %.1f MB; shmem(tmpfs) last %.1f MB" % (
            m["cg_rss_MB"]["p50"], m["cg_rss_MB"]["max"], m["cg_kmem_MB"]["p50"], m["cg_cache_MB"]["first"],
            m["cg_cache_MB"]["last"], m["cg_shmem_MB"]["last"]))
        P("  children caught by the 1 Hz poll (peak RSS kB): %s" % m.get("kids_peak_rss_kb"))
        if o.get("kids_hwm_kb"):
            P("  peak RSS per forked command, 10 Hz poll of VmHWM (kB): %s" % dict(list(o["kids_hwm_kb"].items())[:8]))
        P("  per-second watermark minus cache/shmem (tree anon+kernel, incl. short-lived children): p50 %.1f / p95 %.1f / max %.1f MB" % (
            m["cg_noncache_peak_MB"]["p50"], m["cg_noncache_peak_MB"]["p95"], m["cg_noncache_peak_MB"]["max"]))
    P("\n-- system-wide windows (node counters; msu-collect running vs SIGSTOPped) " + "-" * 2)
    cols = [("cpu_busy_cores", "busy cores", "%.3f"), ("cpu_other_busy_cores", "cpu1-5", "%.3f"), ("cpu0_busy_pct", "cpu0 busy%", "%.1f"),
            ("cpu0_sys_pct", "cpu0 sys%", "%.1f"), ("cpu_iowait_pct_all", "iowait%", "%.2f"),
            ("psi_cpu_some_pct", "PSI cpu%", "%.1f"), ("psi_io_some_pct", "PSI io%", "%.2f"),
            ("phys_write_MBps", "wr MB/s", "%.3f"), ("phys_write_iops", "wr IOPS", "%.1f"),
            ("phys_util_pct", "util%", "%.2f"), ("forks_per_s", "forks/s", "%.1f")]
    P("  %-6s %7s " % ("win", "secs") + " ".join("%10s" % c[1] for c in cols))
    for w in o["windows"]:
        P("  %-6s %7.0f " % (w["win"], w["elapsed_s"]) + " ".join(
            "%10s" % ((c[2] % w[c[0]]) if c[0] in w and not math.isnan(w[c[0]]) else "-") for c in cols))
    P("  on - off (mean of windows; paired diff ± sd across off windows):")
    for key, label, f in cols:
        if key in o["ab"]:
            a = o["ab"][key]
            pd = a["paired_diff_mean"]
            P("    %-11s on %s  off %s  diff %s   paired %s ± %s" % (
                label, f % a["on_mean"], f % a["off_mean"], ("%+" + f[1:]) % a["diff"],
                (("%+" + f[1:]) % pd) if pd is not None else "-",
                (f % a["paired_diff_sd"]) if a["paired_diff_sd"] is not None else "-"))
    P("\n-- what the output consists of (share of raw bytes, loop sections) " + "-" * 8)
    for t in o["output_top"][:10]:
        P("  %5.1f%%  [%s] %-52s %7d samples %9.0f kB" % (t["share_pct"], t["section"], t["cmd"][:52], t["samples"], t["bytes"] / 1e3))
    if o["output_errors"]:
        P("  sources recording errors: " + "; ".join("%s x%d" % (c[:40], n) for n, s_, c in o["output_errors"][:6]))
    P("  final output files: %s" % o["final"]["files"])
    return "\n".join(L)


if __name__ == "__main__":
    d = Path(sys.argv[1])
    res = analyze(d)
    if "--json" in sys.argv:
        json.dump(res, open(sys.argv[sys.argv.index("--json") + 1], "w"), indent=1)
    print(fmt(res))
