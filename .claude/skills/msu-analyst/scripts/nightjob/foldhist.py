#!/usr/bin/env python3
"""Per-night history of the Longhorn snapshot purge, from instance-manager logs: copy time, replica lock
time and replica timeouts for every night the logs still cover.

    foldhist.py <out.json> [--hour HH] <node>=<instance-manager log> ...

For the job hour (default 00, UTC) of each night and every replica found in a log:
  copy_s    'Coalescing A to B' -> 'Replacing A with B'       the purge copy
  lock_s    'Removing old file' -> 'Done replacing disk'      replica write lock held, no I/O served
  unlink_s  'Removing old file' -> 'Hard linking'             the delete of the old snapshot file
Timeouts are the volumes with an engine 'R/W Timeout' line in that hour, from every log given.

Event time is the earlier of the container timestamp and the message's own time= field (+0.999 s), because a
stalled process flushes its log late. Give rotated files of one node under the same node key. A lock is only
measured when the replica logs the end of the step, so a replica that was dropped mid-step is missing.
"""
import datetime as dt
import gzip
import json
import re
import sys
from collections import defaultdict


def ts(s):
    frac = s[20:].rstrip('Z')
    return dt.datetime.strptime(s[:19], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=dt.timezone.utc).timestamp() + (float('0.' + frac) if frac else 0.0)


def opener(path):
    return gzip.open(path, 'rt', errors='replace') if path.endswith('.gz') else open(path, 'rt', errors='replace')


TAG = re.compile(r'\[(pvc-[0-9a-f]{8})[0-9a-f-]*-r-')
ETAG = re.compile(r'\[(pvc-[0-9a-f]{8})')
SNAP = re.compile(r'default--([0-9a-f]{8})-[0-9a-f-]{27}')
MSGT = re.compile(r'time="(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)Z"')
STEPS = (('msg="Coalescing ', 'coal'), ('msg="Replacing disk', 'repdisk'), ('msg="Replacing volume-snap', 'repl'),
         ('msg="Removing old file', 'rmold'), ('msg="Hard linking', 'link'), ('msg="Done replacing disk', 'done'))


def history(logs, hour='00'):
    nights = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))   # day -> node -> vol -> metrics
    to = defaultdict(set)
    for node, path in logs:
        snap2vol, cur, last = {}, {}, None
        with opener(path) as fh:
            for line in fh:
                if line[11:13] != hour:
                    continue
                if 'R/W Timeout' in line:
                    m = ETAG.search(line[:120])
                    to[line[:10]].add(m.group(1) if m else '?')
                    continue
                k = next((kind for needle, kind in STEPS if needle in line), None)
                m = TAG.search(line[:120])
                snaps = SNAP.findall(line)
                if m:
                    last = m.group(1)
                    for s in snaps:
                        snap2vol.setdefault(s, last)
                if not k:
                    continue
                v = m.group(1) if m else next((snap2vol[s] for s in snaps if s in snap2vol), last)
                if v is None:
                    continue
                for s in snaps:
                    snap2vol.setdefault(s, v)
                try:
                    t = ts(line.split(' ', 1)[0])
                except ValueError:
                    continue
                mt = MSGT.search(line)
                if mt:
                    t = min(t, ts(mt.group(1) + '.999Z'))
                d = nights[line[:10]][node][v]
                c = cur.setdefault(v, {})
                if k == 'coal':
                    c['coal'] = t
                elif k == 'repl' and 'coal' in c:
                    d['copy_s'] = d.get('copy_s', 0) + (t - c.pop('coal'))
                elif k == 'rmold':
                    c['rmold'] = t
                elif k == 'link' and 'rmold' in c:
                    d['unlink_s'] = max(d.get('unlink_s', 0), t - c['rmold'])
                elif k == 'done' and 'rmold' in c:
                    d['lock_s'] = max(d.get('lock_s', 0), t - c.pop('rmold'))
    rows = []
    for day in sorted(set(nights) | set(to)):
        r = {'date': day, 'dow': dt.datetime.strptime(day, '%Y-%m-%d').strftime('%a'), 'timeouts': sorted(to.get(day, [])), 'nodes': {}}
        for node, vols in nights[day].items():
            r['nodes'][node] = {v: {k: round(x, 1) for k, x in m.items()} for v, m in vols.items()}
        # copy time per volume: the longest of the nodes (they copy the same data)
        copy = defaultdict(float)
        for vols in r['nodes'].values():
            for v, m in vols.items():
                copy[v] = max(copy[v], m.get('copy_s', 0))
        r['copy_s'] = {v: round(x, 1) for v, x in copy.items()}
        r['total_copy_s'] = round(sum(copy.values()), 1)
        best = max(((m.get('lock_s', 0), v, node) for node, vols in r['nodes'].items() for v, m in vols.items()), default=(0, '', ''))
        r['max_lock'] = {'s': best[0], 'vol': best[1], 'node': best[2]}
        rows.append(r)
    return rows


def main():
    a = sys.argv[1:]
    if len(a) < 2:
        raise SystemExit(__doc__)
    hour = '00'
    if '--hour' in a:
        i = a.index('--hour'); hour = '%02d' % int(a[i + 1]); del a[i:i + 2]
    rows = history([tuple(x.split('=', 1)) for x in a[1:]], hour)
    with open(a[0], 'w') as fh:
        json.dump(rows, fh)
    print(f"{'night':14} {'copy s':>7} {'longest copy':>22} {'max lock s':>10}  timeouts")
    for r in rows:
        big = max(r['copy_s'].items(), key=lambda kv: kv[1], default=('', 0))
        print(f"{r['dow']} {r['date']} {r['total_copy_s']:7.0f} {big[0]:>13} {big[1]:7.0f}s {r['max_lock']['s']:10.1f}  {', '.join(r['timeouts'])}")


if __name__ == '__main__':
    main()
