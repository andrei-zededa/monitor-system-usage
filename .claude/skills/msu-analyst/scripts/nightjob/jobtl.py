#!/usr/bin/env python3
"""Per-volume timeline of one run of the Longhorn recurring snapshot job, from instance-manager logs.

    jobtl.py <fromISO> <toISO> <node>=<instance-manager log> ... [--json out.json]

Give the instance-manager container log of every storage node (plain or .gz; repeat a node key for rotated
files). For every volume the script reports, per node:

  snapshot   replica 'starts to snapshot' -> 'Finished creating disk'
  copy       'Coalescing A to B' -> 'Replacing A with B'       the purge copy, done by the sync-agent
  locked     'Removing old file' -> 'Done replacing disk'      Replica.ReplaceDisk holds the replica's write
                                                               lock here, so the replica serves no I/O
  delete     'Removing old file' -> 'Hard linking'             the unlink of the old snapshot file

and, from the engine's log, how long guest I/O was held for the snapshot (first 'Starting to snapshot:' to
last 'Finished to snapshot:') plus any 'R/W Timeout' lines.

Event time is the earlier of the container timestamp and the message's own time= field (+0.999 s): a stalled
process flushes its log late, and then the message time (1 s resolution) is the better one.
"""
import datetime as dt
import gzip
import json
import re
import sys
from collections import defaultdict


def ts(s):
    base, frac = s[:19], s[20:].rstrip('Z')
    t = dt.datetime.strptime(base, '%Y-%m-%dT%H:%M:%S').replace(tzinfo=dt.timezone.utc).timestamp()
    return t + (float('0.' + frac) if frac else 0.0)


def opener(path):
    return gzip.open(path, 'rt', errors='replace') if path.endswith('.gz') else open(path, 'rt', errors='replace')


TAG = re.compile(r'\[(pvc-[0-9a-f]{8})[0-9a-f-]*-([er])-[0-9a-f]+\]')
PVC = re.compile(r'(pvc-[0-9a-f]{8})-[0-9a-f]{4}-')
SNAP = re.compile(r'default--([0-9a-f]{8})-[0-9a-f-]{27}')
MSG = re.compile(r'msg="((?:[^"\\]|\\.)*)"')
MSGT = re.compile(r'time="(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)Z"')
KINDS = (('Starting snapshot', 'eng_start'), ('Requesting system sync', 'eng_sync'), ('Starting to snapshot:', 'eng_rep_start'),
         ('Finished to snapshot:', 'eng_rep_done'), ('Finished snapshot', 'eng_done'), ('Replica server starts to snapshot', 'rep_snap_start'),
         ('Starting to create disk', 'rep_create_start'), ('Finished creating disk', 'rep_create_done'), ('Marking disk', 'rep_mark'),
         ('Prepare removing disk', 'rep_prep'), ('Coalescing', 'rep_coalesce'), ('Replacing disk', 'rep_replace_disk'),
         ('Replacing ', 'rep_replace'), ('Removing old file', 'rep_rmold'), ('Hard linking', 'rep_hardlink'),
         ('Done replacing disk', 'rep_done'), ('Removing disk', 'rep_rmdisk'), ('Purging snapshots', 'im_purge'),
         ('Removing snapshots', 'im_remove'), ('Snapshotting volume', 'im_snap'), ('Setting replica', 'rep_err'))


def collect(t0s, t1s, logs):
    """logs: [(node, path)]. Returns the sorted event list [(t, node, vol, kind, msg)]."""
    T0, T1 = ts(t0s + '.0Z' if len(t0s) == 19 else t0s), ts(t1s + '.0Z' if len(t1s) == 19 else t1s)
    days = {dt.datetime.fromtimestamp(x, dt.timezone.utc).strftime('%Y-%m-%d') for x in (T0, T1 - 1)}
    ev = []
    for node, path in logs:
        snap2vol, last_tag = {}, None
        with opener(path) as fh:
            for line in fh:
                if line[:10] not in days:
                    continue
                sp = line.find(' ')
                try:
                    t = ts(line[:sp])
                except ValueError:
                    continue
                if t < T0 or t >= T1:
                    continue
                m = MSG.search(line)
                if not m:
                    continue
                msg = m.group(1)
                mt = MSGT.search(line)
                if mt:
                    t = min(t, ts(mt.group(1) + '.999Z'))
                tg = TAG.search(line[:160])
                vol = tg.group(1) if tg else None
                if not vol:
                    pm = PVC.search(line)
                    vol = pm.group(1) if pm else None
                snaps = SNAP.findall(line)
                if vol:
                    for s in snaps:
                        snap2vol.setdefault(s, vol)
                else:
                    vol = next((snap2vol[s] for s in snaps if s in snap2vol), None)
                if 'R/W Timeout' in msg:
                    kind = 'rw_timeout'
                else:
                    kind = next((k for prefix, k in KINDS if msg.startswith(prefix)), None)
                if tg:
                    last_tag = tg.group(1)
                if not kind:
                    continue
                ev.append((t, node, vol or last_tag or '?', kind, msg[:100]))
    ev.sort()
    return ev


def timeline(ev):
    """Fold the events into one row per volume."""
    vols = defaultdict(lambda: defaultdict(dict))
    eng = defaultdict(dict)
    for t, node, vol, kind, msg in ev:
        d = vols[vol][node]
        e = eng[vol]
        if kind == 'eng_start':
            e.setdefault('start', t); e['node'] = node
        elif kind == 'eng_sync':
            e.setdefault('sync', t)
        elif kind == 'eng_rep_start':
            e.setdefault('lock0', t)
        elif kind == 'eng_rep_done':
            e['lock1'] = t
        elif kind == 'eng_done':
            e['done'] = t
        elif kind == 'rep_snap_start':
            d.setdefault('snap0', t)
        elif kind == 'rep_create_done':
            d['snap1'] = t
        elif kind == 'rep_prep':
            d.setdefault('purge0', t)
        elif kind == 'rep_coalesce':
            d.setdefault('coal0', t)
        elif kind == 'rep_replace':
            d.setdefault('coal1', t)
        elif kind == 'rep_rmold':
            d.setdefault('lock0', t)
        elif kind == 'rep_hardlink':
            d.setdefault('link0', t)
        elif kind == 'rep_done':
            d['purge1'] = t
        elif kind in ('rw_timeout', 'rep_err'):
            e.setdefault('timeouts', []).append([t, kind, msg])
    rows = []
    first = lambda v: eng[v].get('start') or min([x.get('snap0', 9e18) for x in vols[v].values()] + [9e18])
    for vol in sorted(vols, key=first):
        if vol == '?' and not any(vols[vol].values()):
            continue
        e = eng.get(vol, {})
        rows.append({'vol': vol, 'engine_node': e.get('node'), 'start': e.get('start'), 'sync': e.get('sync'),
                     'lock0': e.get('lock0'), 'lock1': e.get('lock1'), 'done': e.get('done'),
                     'freeze_s': (e['lock1'] - e['lock0']) if 'lock0' in e and 'lock1' in e else None,
                     'timeouts': e.get('timeouts', []), 'nodes': {n: d for n, d in vols[vol].items()}})
    return rows


def main():
    a = sys.argv[1:]
    if len(a) < 3:
        raise SystemExit(__doc__)
    jout = None
    if '--json' in a:
        i = a.index('--json'); jout = a[i + 1]; del a[i:i + 2]
    logs = [tuple(x.split('=', 1)) for x in a[2:]]
    nodes = list(dict.fromkeys(n for n, _ in logs))
    ev = collect(a[0], a[1], logs)
    rows = timeline(ev)
    hms = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%H:%M:%S.%f')[:-3] if t else '-'
    f = lambda d, x, y: f"{d[y] - d[x]:6.1f}" if x in d and y in d else '     -'
    print(f"{'volume':13} {'engine':7} {'job start':12} {'I/O held':>8} | " + ' | '.join(f"{n}: snap  copy locked delete" for n in nodes))
    for r in rows:
        cells = [f"{f(r['nodes'].get(n, {}), 'snap0', 'snap1')} {f(r['nodes'].get(n, {}), 'coal0', 'coal1')} "
                 f"{f(r['nodes'].get(n, {}), 'lock0', 'purge1')} {f(r['nodes'].get(n, {}), 'lock0', 'link0')}" for n in nodes]
        fr = f"{r['freeze_s']:8.2f}" if r['freeze_s'] is not None else '       -'
        print(f"{r['vol']:13} {r['engine_node'] or '?':7} {hms(r['start']):12} {fr} | " + ' | '.join(cells))
        for t, kind, msg in r['timeouts']:
            if kind == 'rw_timeout':
                print(f"      !! {hms(t)} {msg}")
    allt = [x for r in rows for d in r['nodes'].values() for x in d.values()]
    if allt:
        print(f"\nfirst event {hms(min(allt))}  last event {hms(max(allt))}  ({max(allt) - min(allt):.1f} s)")
    if jout:
        with open(jout, 'w') as fh:
            json.dump({'nodes': nodes, 'rows': rows, 'events': ev}, fh)


if __name__ == '__main__':
    main()
