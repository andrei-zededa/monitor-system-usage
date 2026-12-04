#!/usr/bin/env python3
"""Nightly Longhorn job analysis for an EVE-K cluster: from collect-info archives with msu captures to an
HTML report.

    run.py <config.json>                  run every step that is out of date and write the report
    run.py <config.json> --force          redo the msu extraction as well
    run.py <config.json> labels           print the volumes of the newest support bundle with suggested labels
    run.py <config.json> timeline         print the job timeline of the night and stop
    run.py <config.json> history          print the per-night purge history and stop

The config names the extracted collect-info directory of every storage node and the night to analyse; see
config.example.json. Everything else is found inside the collect-info: the msu segments
(persist-newlog/msu.cbor*), the Longhorn instance-manager logs, the support bundle, device and pod names.

Steps: support bundles -> job timeline and history (logs) -> time windows -> msu extraction (msux.py, via
msucut) -> numbers (rep_data.py) -> HTML (rep_html.py). Derived files go to the work directory.
"""
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import foldhist  # noqa: E402
import jobtl  # noqa: E402
import lhbundle  # noqa: E402
from msulib import T, iso, hms, load  # noqa: E402

REPO = os.path.abspath(os.path.join(HERE, *['..'] * 5))      # nightjob -> scripts -> msu-analyst -> skills -> .claude -> repo


def die(msg):
    raise SystemExit('run.py: ' + msg)


def py(script, *args):
    """Run one of the sibling scripts isolated (-I): they parse files that come from customer nodes."""
    r = subprocess.run([sys.executable, '-I', os.path.join(HERE, script), *args])
    if r.returncode:
        die(f'{script} failed')


def find_msucut(cfg, work):
    for cand in (cfg.get('msucut'), os.environ.get('MSUCUT'), os.path.join(work, 'msucut'), os.path.join(REPO, 'msu_overhead', 'bin', 'msucut'), shutil.which('msucut')):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return os.path.abspath(cand)
    src = os.path.join(REPO, 'msu_overhead', 'tools', 'msucut')
    if os.path.isdir(src) and shutil.which('go'):
        out = os.path.join(work, 'msucut')
        print('building msucut from', src)
        if subprocess.run(['go', 'build', '-o', out, '.'], cwd=src).returncode == 0:
            return out
    die('msucut not found. Build it with "cd msu_overhead/tools/msucut && go build -o msucut ." in the monitor-system-usage repository '
        'and point "msucut" in the config (or $MSUCUT) at the binary.')


def discover(node, base):
    ci = os.path.join(base, node['collect_info'])
    if not os.path.isdir(ci):
        die(f"collect-info directory of {node['key']} not found: {ci}")
    seg = glob.glob(os.path.join(ci, 'persist-newlog', 'msu.cbor*'))
    order = lambda p: -int(m.group(1)) if (m := re.search(r'msu\.cbor\.(\d+)(\.gz)?$', p)) else 1    # msu.cbor.5 ... msu.cbor.1, msu.cbor
    seg = sorted((p for p in seg if re.search(r'msu\.cbor(\.\d+)?(\.gz)?$', p)), key=order)
    if not seg:
        die(f"no msu capture (persist-newlog/msu.cbor*) in {ci}; list only nodes that ran msu-collect")
    logs = sorted(glob.glob(os.path.join(ci, 'persist-kubelog', 'pods', 'longhorn-system_instance-manager-*', '*', '*')),
                  key=lambda p: (os.path.basename(p) in ('0.log',) or re.fullmatch(r'\d+\.log', os.path.basename(p)) is not None, p))
    if not logs:
        die(f"no Longhorn instance-manager log under {ci}/persist-kubelog/pods")
    return {'key': node['key'], 'label': node.get('label', node['key']), 'short': node.get('short', node.get('label', node['key'])), 'collect_info': ci,
            'msu': seg, 'logs': logs, 'pods_dir': os.path.join(ci, 'persist-kubelog', 'pods'), 'lsdev': os.path.join(ci, 'ls-lRa-dev'),
            'events': os.path.join(ci, 'persist-kubelog', 'all-kube-events-sorted.log'),
            'bundles': sorted(glob.glob(os.path.join(ci, 'persist-kubelog', 'longhornsupportbundle_*.zip')))}


def bundles(nodes, work):
    """Extract every support bundle once; return (newest bundle json, all bundle jsons)."""
    out = {}
    for n in nodes:
        for z in n['bundles']:
            name = os.path.basename(z)[:-4]
            jpath = os.path.join(work, 'bundles', name + '.json')
            if name in out:
                continue
            if not os.path.exists(jpath):
                d = lhbundle.safe_extract(z, os.path.join(work, 'bundles', name))
                b = lhbundle.read(d)
                if not b:
                    continue
                with open(jpath, 'w') as fh:
                    json.dump(b, fh)
            out[name] = jpath
    stamp = lambda name: re.search(r'(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)', name).group(1) if re.search(r'\d{4}-\d\d-\d\dT', name) else name
    ordered = [out[k] for k in sorted(out, key=stamp)]
    return (ordered[-1] if ordered else None), ordered


def labels(cfg, newest):
    """Volume labels keyed by the short id the logs use ('pvc-' + the first 8 hex digits of the PVC name)."""
    vols = {}
    if newest:
        for name, lab in lhbundle.suggest_labels(json.load(open(newest))['volumes']).items():
            vols[name[:12]] = lab
    for k, v in (cfg.get('volumes') or {}).items():     # the config wins; its keys may be shorter prefixes
        k = k[:12]
        for short in [s for s in vols if s.startswith(k)]:
            vols[short] = v
        vols[k] = v
    return vols


def main():
    a = sys.argv[1:]
    if not a or a[0] in ('-h', '--help'):
        raise SystemExit(__doc__)
    force = '--force' in a
    a = [x for x in a if x != '--force']
    cfg_path = os.path.abspath(a[0]); base = os.path.dirname(cfg_path)
    cfg = json.load(open(cfg_path))
    cmd = a[1] if len(a) > 1 else 'report'
    work = os.path.join(base, cfg.get('workdir', 'work'))
    os.makedirs(os.path.join(work, 'bundles'), exist_ok=True)
    nodes = [discover(n, base) for n in cfg['nodes']]
    newest, allb = bundles(nodes, work)
    vols = labels(cfg, newest)
    if cmd == 'labels':
        if not newest:
            die('no Longhorn support bundle in the collect-info directories')
        b = json.load(open(newest))
        print('# from', os.path.basename(newest))
        for name, lab in sorted(lhbundle.suggest_labels(b['volumes']).items(), key=lambda kv: kv[1]):
            v = b['volumes'][name]
            print(f'  "{name[:12]}": "{vols.get(name[:12], lab)}",    # {lab}; workload {v["workload"] or "-"}; engine on {v["node"] or "-"}')
        return
    hour = int(cfg.get('job_hour', 0))
    night = cfg['night']
    j0 = f'{night}T{hour:02d}:00:00'
    JOB0 = T(j0)
    # ---- timeline of the night and history of all nights, from the instance-manager logs
    logargs = [(n['key'], p) for n in nodes for p in n['logs']]
    ev = jobtl.collect(j0, iso(JOB0 + 3600)[:19], logargs)
    rows = jobtl.timeline(ev)
    jt = os.path.join(work, 'jobtl.json')
    with open(jt, 'w') as fh:
        json.dump({'nodes': [n['key'] for n in nodes], 'rows': rows, 'events': ev}, fh)
    times = [x for r in rows for d in r['nodes'].values() for x in d.values()]
    if not times:
        die(f'the instance-manager logs show no snapshot or purge step between {j0} and one hour later. Check "night" and "job_hour" (UTC).')
    if cmd == 'timeline':
        subprocess.run([sys.executable, '-I', os.path.join(HERE, 'jobtl.py'), j0, iso(JOB0 + 3600)[:19]] + [f'{k}={p}' for k, p in logargs])
        return
    hist = foldhist.history(logargs, '%02d' % hour)
    fh_path = os.path.join(work, 'foldhist.json')
    with open(fh_path, 'w') as fh:
        json.dump(hist, fh)
    if cmd == 'history':
        subprocess.run([sys.executable, '-I', os.path.join(HERE, 'foldhist.py'), os.devnull, '--hour', str(hour)] + [f'{k}={p}' for k, p in logargs])
        return
    # ---- windows: the job, a chart window around it, and the hour before as the baseline
    JE = max(times)
    w = cfg.get('windows') or {}
    job_w = [T(x) for x in w['job']] if w.get('job') else [JOB0, max(JOB0 + 60, math.ceil((JE + 10) / 5) * 5)]
    chart_w = [T(x) for x in w['chart']] if w.get('chart') else [JOB0 - 300, max(JOB0 + 300, math.ceil((job_w[1] + 180) / 60) * 60)]
    base_w = [T(x) for x in w['baseline']] if w.get('baseline') else [JOB0 - 3600, JOB0 - 300]
    print(f'job {hms(min(times))}-{hms(JE)}; job window {hms(job_w[0])}-{hms(job_w[1])}, charts {hms(chart_w[0])}-{hms(chart_w[1])}, baseline {hms(base_w[0])}-{hms(base_w[1])} (UTC)')
    # ---- msu extraction
    msucut = find_msucut(cfg, work)
    ext0, ext1 = iso(min(base_w[0], chart_w[0]) - 120), iso(max(chart_w[1], job_w[1]) + 120)
    for n in nodes:
        n['full'] = os.path.join(work, n['key'] + '.full.pkl'); n['lite'] = os.path.join(work, n['key'] + '.lite.pkl')
        meta_p = os.path.join(work, n['key'] + '.extract.json')
        meta = {'files': [[p, os.path.getsize(p), int(os.path.getmtime(p))] for p in n['msu']], 'window': [ext0, ext1]}
        old = json.load(open(meta_p)) if os.path.exists(meta_p) else None
        if force or old != meta or not (os.path.exists(n['full']) and os.path.exists(n['lite'])):
            print(f"extracting the msu capture of {n['key']} ({len(n['msu'])} segments)")
            py('msux.py', msucut, n['lite'], '-', '-', 'lite', *n['msu'])
            py('msux.py', msucut, n['full'], ext0, ext1, 'full', *n['msu'])
            with open(meta_p, 'w') as fh:
                json.dump(meta, fh)
        cov = load(n['lite'])['B']['cpu']['ts']
        if not (cov[0] <= base_w[0] + 600 and cov[-1] >= job_w[1]):
            die(f"the msu capture of {n['key']} covers {iso(cov[0])} to {iso(cov[-1])}, which does not include the baseline and job windows of {night}. "
                'Pick a night inside the capture, or set "windows" in the config.')
    # ---- numbers, then the page
    out = os.path.join(base, cfg.get('output', 'report.html'))
    resolved = {'title': cfg.get('title'), 'subtitle': cfg.get('subtitle', ''), 'night': night, 'job_hour': hour,
                'windows': {'job': job_w, 'chart': chart_w, 'base': base_w}, 'volumes': vols, 'history_volume': cfg.get('history_volume'),
                'nodes': [{k: n[k] for k in ('key', 'label', 'short', 'full', 'lite', 'pods_dir', 'lsdev', 'events')} for n in nodes],
                'jobtl': jt, 'foldhist': fh_path, 'bundle': newest, 'bundles': allb}
    rp = os.path.join(work, 'resolved.json')
    with open(rp, 'w') as fh:
        json.dump(resolved, fh, indent=1)
    data = os.path.join(work, 'report.json')
    py('rep_data.py', rp, data)
    notes = os.path.join(base, cfg['notes']) if cfg.get('notes') else ''
    if notes and not os.path.exists(notes):
        print('note: notes file', notes, 'does not exist yet; the report is written without analyst notes')
    py('rep_html.py', data, out, notes)


if __name__ == '__main__':
    main()
