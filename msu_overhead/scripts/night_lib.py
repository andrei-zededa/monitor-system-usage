"""Helpers shared by the night_*.py analysis scripts (see night_extract.py)."""
import pickle
from datetime import datetime, timezone

import numpy as np

HZ = 100
CPU_FIELDS = ["user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal", "guest", "guest_nice"]
# /proc/diskstats columns after the device name.
DS = {"rd_ios": 0, "rd_merges": 1, "rd_sec": 2, "rd_ms": 3, "wr_ios": 4, "wr_merges": 5, "wr_sec": 6, "wr_ms": 7,
      "inflight": 8, "io_ms": 9, "wq_ms": 10, "dc_ios": 11, "dc_merges": 12, "dc_sec": 13, "dc_ms": 14,
      "fl_ios": 15, "fl_ms": 16}


def load(path):
    with open(path, "rb") as fh:
        return pickle.load(fh)


def T(s):
    """'2026-12-01T00:00:00' (UTC) -> unix seconds."""
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def hms(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M:%S")


def dhm(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%d %H:%M")


def rate(ts, v):
    """Per-second rate of a cumulative counter between consecutive samples.

    Returns (t_end, dt, rate); rate[i] covers (ts[i], ts[i+1]]."""
    dt = np.diff(ts)
    return ts[1:], dt, np.diff(v) / dt


def window(ts, t0, t1):
    """Indices of the samples with t0 <= ts < t1."""
    return np.nonzero((ts >= t0) & (ts < t1))[0]


def delta(ts, v, t0, t1):
    """Increase of a cumulative counter between the samples nearest to t0 and t1,
    and the time actually covered."""
    i0 = int(np.searchsorted(ts, t0))
    i1 = int(np.searchsorted(ts, t1))
    i0 = min(max(i0, 0), len(ts) - 1)
    i1 = min(max(i1, 0), len(ts) - 1)
    return v[i1] - v[i0], ts[i1] - ts[i0]


def cpu_pct(d, t0, t1, cpu="cpu"):
    """CPU time split in the window, as percent of the capacity of `cpu`."""
    c = d["B"]["cpu"]
    ts, v = c["ts"], c[cpu]
    i0 = min(int(np.searchsorted(ts, t0)), len(ts) - 1)
    i1 = min(int(np.searchsorted(ts, t1)), len(ts) - 1)
    dv = v[i1] - v[i0]
    tot = dv[:8].sum()
    if tot <= 0:
        return dict({k: 0.0 for k in CPU_FIELDS}, busy=0.0)
    out = {k: 100.0 * dv[i] / tot for i, k in enumerate(CPU_FIELDS)}
    out["busy"] = 100.0 - out["idle"] - out["iowait"]
    return out


def ncpu(d):
    return sum(1 for k in d["B"]["cpu"] if k.startswith("cpu") and k != "cpu")
