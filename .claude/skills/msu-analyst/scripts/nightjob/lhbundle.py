#!/usr/bin/env python3
"""Read the parts of a Longhorn support bundle that the nightly-job analysis needs, without a YAML library.

    lhbundle.py <bundle .zip | extracted bundle dir> [--extract-to DIR] [--json out.json]

EVE-K puts a bundle into every collect-info (persist-kubelog/longhornsupportbundle_*.zip). From its
yamls/namespaced/longhorn-system/longhorn.io/v1beta2/*.yaml this prints and returns:

  volumes     PVC name, size, workload (the VM instance that uses it), state
  snapshots   per volume: creation time and size of every snapshot (the size of a snapshot is the data
              written between it and the one before, which is what the next-but-one purge will copy)
  jobs        recurring jobs: task, cron, retain, concurrency
  settings    the settings that matter here (timeouts, snapshot integrity, purge, rebuild limits)

A zip is extracted with path checks (bundles come from customer nodes; treat them as untrusted input).
"""
import json
import os
import re
import sys
import zipfile

SETTINGS = re.compile(r'timeout|snapshot|purge|concurrent|rebuild|salvage|backup-target$|data-integrity|replica-replenish')


def safe_extract(zip_path, dest):
    dest = os.path.realpath(dest)
    os.makedirs(dest, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename
            if name.startswith('/') or '..' in name.split('/'):
                continue
            target = os.path.realpath(os.path.join(dest, name))
            if not (target == dest or target.startswith(dest + os.sep)):
                continue
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            if '/yamls/' not in '/' + name:
                continue                      # only the object dumps are needed
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, 'wb') as out:
                out.write(src.read())
    return dest


def yaml_dir(root):
    for d, _, files in os.walk(root):
        if d.endswith(os.path.join('longhorn.io', 'v1beta2')) and 'volumes.yaml' in files:
            return d
    return None


def items(path):
    if not os.path.exists(path):
        return []
    text = open(path, errors='replace').read()
    return re.split(r'\n- apiVersion:', '\n' + text)[1:]


def block(item, key):
    """Text of the top-level block '  <key>:' of one list item."""
    m = re.search(r'\n  ' + key + r':\n((?:    .*\n?|\n)+)', item)
    return m.group(1) if m else ''


def field(text, key, indent=4):
    m = re.search(r'^' + ' ' * indent + re.escape(key) + r': *"?([^"\n]*)"?', text, re.M)
    return m.group(1).strip() if m else ''


def num(s):
    try:
        return int(float(s))
    except ValueError:
        return 0


def read(root):
    d = yaml_dir(root)
    if not d:
        return None
    out = {'dir': d, 'volumes': {}, 'snapshots': {}, 'jobs': [], 'settings': {}}
    for it in items(os.path.join(d, 'volumes.yaml')):
        meta, spec, status = block(it, 'metadata'), block(it, 'spec'), block(it, 'status')
        name = field(meta, 'name')
        wl = re.search(r'workloadName: *(\S+)', status)
        pvc = re.search(r'pvcName: *(\S+)', status)
        out['volumes'][name] = {'size': num(field(spec, 'size')), 'replicas': num(field(spec, 'numberOfReplicas')), 'node': field(spec, 'nodeID'),
                                'workload': wl.group(1) if wl else '', 'pvc': pvc.group(1) if pvc else '',
                                'state': field(status, 'state'), 'robustness': field(status, 'robustness'), 'actual_size': num(field(status, 'actualSize'))}
    for it in items(os.path.join(d, 'snapshots.yaml')):
        spec, status = block(it, 'spec'), block(it, 'status')
        vol = field(spec, 'volume')
        if not vol:
            continue
        out['snapshots'].setdefault(vol, []).append({'name': field(block(it, 'metadata'), 'name'), 'created': field(status, 'creationTime'),
                                                     'size': num(field(status, 'size')), 'user': field(status, 'userCreated') == 'true',
                                                     'removed': field(status, 'markRemoved') == 'true'})
    for v in out['snapshots'].values():
        v.sort(key=lambda s: s['created'])
    for it in items(os.path.join(d, 'recurringjobs.yaml')):
        spec = block(it, 'spec')
        out['jobs'].append({'name': field(spec, 'name'), 'task': field(spec, 'task'), 'cron': field(spec, 'cron'), 'retain': num(field(spec, 'retain')),
                            'concurrency': num(field(spec, 'concurrency')), 'groups': re.findall(r'^    - (\S+)', spec, re.M)})
    for it in items(os.path.join(d, 'settings.yaml')):
        name = field(block(it, 'metadata'), 'name')
        if name and SETTINGS.search(name):
            out['settings'][name] = field(it, 'value', 2)
    return out


def workload_app(workload):
    """'myapp-3e7e8-0abc12' (KubeVirt VMI name made by EVE) -> 'myapp'."""
    return re.sub(r'-[0-9a-f]{5}-[0-9a-z]{6}$', '', workload) if workload else ''


def size_label(n):
    for unit, f in (('TiB', 2 ** 40), ('GiB', 2 ** 30), ('MiB', 2 ** 20)):
        if n >= f:
            v = n / f
            return f'{v:.0f} {unit}' if abs(v - round(v)) < 0.05 else f'{v:.1f} {unit}'
    return f'{n} B'


def suggest_labels(volumes):
    """A readable label per volume: '<app> <size>', made unique."""
    labels, seen = {}, {}
    for name, v in sorted(volumes.items(), key=lambda kv: (workload_app(kv[1]['workload']), kv[1]['size'], kv[0])):
        app = workload_app(v['workload'])
        lab = f"{app.upper()} {size_label(v['size'])}" if app else f"{name[:12]} {size_label(v['size'])}"
        seen[lab] = seen.get(lab, 0) + 1
        labels[name] = lab if seen[lab] == 1 else f'{lab} #{seen[lab]}'
    return labels


def main():
    a = sys.argv[1:]
    if not a:
        raise SystemExit(__doc__)
    jout = dest = None
    for opt in ('--json', '--extract-to'):
        if opt in a:
            i = a.index(opt)
            if opt == '--json':
                jout = a[i + 1]
            else:
                dest = a[i + 1]
            del a[i:i + 2]
    src = a[0]
    if src.endswith('.zip'):
        src = safe_extract(src, dest or os.path.splitext(src)[0] + '.extracted')
    b = read(src)
    if not b:
        raise SystemExit('no longhorn.io/v1beta2 YAML found under ' + src)
    labels = suggest_labels(b['volumes'])
    print('volumes (suggested "volumes" entries for the config):')
    for name, v in sorted(b['volumes'].items(), key=lambda kv: labels[kv[0]]):
        print(f'  "{name[:12]}": "{labels[name]}",   # workload {v["workload"] or "-"}, {v["state"]}/{v["robustness"]}, engine on {v["node"] or "-"}')
    print('\nrecurring jobs:')
    for j in b['jobs']:
        print(f"  {j['name']}: task={j['task']} cron='{j['cron']}' retain={j['retain']} concurrency={j['concurrency']} groups={','.join(j['groups'])}")
    print('\nsettings:')
    for k, v in sorted(b['settings'].items()):
        print(f'  {k} = {v}')
    print('\nsnapshots (created, size):')
    for vol, snaps in sorted(b['snapshots'].items(), key=lambda kv: labels.get(kv[0], kv[0])):
        print(f'  {labels.get(vol, vol)}')
        for s in snaps:
            print(f"     {s['created']:22} {s['size'] / 1e9:10.2f} GB{'' if s['user'] else '  (system)'}{'  removed' if s['removed'] else ''}")
    if jout:
        with open(jout, 'w') as fh:
            json.dump(b, fh)


if __name__ == '__main__':
    main()
