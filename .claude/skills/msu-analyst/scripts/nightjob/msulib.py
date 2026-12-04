"""Helpers shared by the nightjob scripts."""
import datetime as dt
import gzip
import pickle
import re

UTC = dt.timezone.utc


def T(s):
    """'2026-12-04T00:00:00' (UTC, optional trailing Z) -> unix seconds."""
    return dt.datetime.fromisoformat(s.rstrip('Z')).replace(tzinfo=UTC).timestamp()


def iso(t):
    return dt.datetime.fromtimestamp(t, UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def hms(t):
    return dt.datetime.fromtimestamp(t, UTC).strftime('%H:%M:%S')


def load(path):
    with open(path, 'rb') as fh:
        return pickle.load(fh)


def opener(path):
    """Open a plain or gzip-compressed text file."""
    if str(path).endswith('.gz'):
        return gzip.open(path, 'rt', errors='replace')
    return open(path, 'rt', errors='replace')


def nvmes(d):
    """NVMe whole-disk devices present in an extracted capture, sorted."""
    return sorted(k for k in d['B']['disk'] if re.fullmatch(r'nvme\d+n\d+', k))


def pool(d):
    """Name of the ZFS pool whose kstats are in the capture (EVE uses 'persist')."""
    for k in d['B']:
        m = re.fullmatch(r'zfs_(.+)_iostats', k)
        if m:
            return m.group(1)
    return None


def busiest_zvol(d):
    """The zvol (zdN) with the most sectors written in the capture."""
    best, name = -1, None
    for k, x in d['B']['disk'].items():
        if re.fullmatch(r'zd\d+', k) and len(x['ts']) > 1:
            w = x['v'][-1, 6] - x['v'][0, 6]
            if w > best:
                best, name = w, k
    return name


def vol_label(vols, name):
    """Label of a Longhorn volume: exact key, else the longest configured prefix, else the name."""
    if not name:
        return '?'
    if name in vols:
        return vols[name]
    best = ''
    for k in vols:
        if name.startswith(k) and len(k) > len(best):
            best = k
    return vols[best] if best else name
