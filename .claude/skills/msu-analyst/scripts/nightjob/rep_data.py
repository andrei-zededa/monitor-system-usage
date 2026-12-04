#!/usr/bin/env python3
"""Compute every number and series of the nightly-job report into one JSON file.

    rep_data.py <resolved.json> <out.json>

<resolved.json> is written by run.py: the analysis windows, and per node the extracted msu pickles (msux.py)
and the collect-info files used for names. Counters are differenced between consecutive samples; nothing here
is specific to one cluster.
"""
import datetime as dt
import json
import os
import re
import sys
from collections import defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from msulib import T, load, nvmes, pool as pool_name, busiest_zvol, vol_label  # noqa: E402

R = lambda x, n=2: (None if x is None or (isinstance(x, float) and x != x) else round(float(x), n))
L = lambda a, n=2: [R(v, n) for v in a]
G = 1048576.0


def win(ts, a, b):
    return (ts >= a) & (ts <= b)


def delta(s, k, a, b):
    if s is None or k not in s:
        return 0.0, 0.0
    m = win(s['ts'], a, b)
    if m.sum() < 2:
        return 0.0, 0.0
    return float(s[k][m][-1] - s[k][m][0]), float(s['ts'][m][-1] - s['ts'][m][0])


def app_of(vmi):
    """EVE names a KubeVirt VMI '<app>-<5 hex>-<6 chars>'; give back the app part."""
    return re.sub(r'-[0-9a-f]{5}-[0-9a-z]{6}$', '', vmi)


def vm_name(cmd):
    m = re.search(r'guest=(?:[^_,\s]*_)?([^,\s]+)', cmd)
    return app_of(m.group(1)).upper() if m else '?'


def make_group(vols):
    def vol_of(c):
        m = re.search(r'(pvc-[0-9a-f]{8})', c)
        return vol_label(vols, m.group(1)) if m else '?'

    def group(c):
        if c.startswith('['):
            n = re.sub(r'[-_]?\d+$', '', re.sub(r'/.*', '', c.strip('[]')))
            return {'z_wr_iss': 'ZFS write issue threads (z_wr_iss)', 'z_wr_int': 'ZFS write interrupt threads (z_wr_int)',
                    'z_rd_int': 'ZFS read interrupt threads (z_rd_int)', 'zvol_tq': 'zvol task queue (zvol_tq)',
                    'kworker': 'kernel workers (kworker)', 'txg_sync': 'txg_sync', 'dp_sync_taskq': 'dp_sync_taskq',
                    'jbd': 'ext4 journal (jbd2)'}.get(n, 'kernel: ' + n)
        first = c.split()[0] if c.split() else c
        if 'longhorn' in c and ' replica ' in c: return 'Longhorn replica, all volumes'
        if 'longhorn' in c and ' sync-agent ' in c: return 'Longhorn sync-agent: ' + vol_of(c)
        if 'longhorn' in c and ' controller ' in c: return 'Longhorn engines, all volumes'
        if 'instance-manager' in first: return 'Longhorn instance-manager'
        if 'longhorn-manager' in c: return 'Longhorn manager'
        if '/tgtd' in first or c.startswith('tgtd'): return 'tgtd (iSCSI target)'
        if 'qemu-kvm' in first or 'qemu-system' in first: return 'VM ' + vm_name(c)
        if 'k3s server' in c[:60]: return 'k3s server'
        if 'cluster-init.sh' in c: return 'cluster-init.sh'
        return first.rsplit('/', 1)[-1][:28]
    return group


def hardware(init):
    hw = {}
    for line in init.get('lscpu', '').split('\n'):
        k, _, v = line.partition(':')
        if k.strip() in ('Model name', 'CPU(s)', 'Thread(s) per core', 'Core(s) per socket', 'Socket(s)'):
            hw[k.strip()] = v.strip()
    m = re.search(r'Total online memory:\s*(\S+)', init.get('lsmem', ''))
    if m:
        hw['memory'] = m.group(1)
    return hw


def node_data(nc, W, vols, jobrows):
    CH0, CH1 = W['chart']; JOB0, JOB1 = W['job']; BASE0, BASE1 = W['base']
    d = load(nc['full']); lite = load(nc['lite'])
    A, B = d['A'], d['B']
    group = make_group(vols)
    out = {'hw': hardware(d.get('init', {}))}
    # ---------------- CPU
    c = B['cpu']; ts = c['ts']
    ncpu = sum(1 for k in c if re.fullmatch(r'cpu\d+', k))
    dv = np.diff(c['cpu'], axis=0); tot = dv[:, :8].sum(axis=1); te = ts[1:]; dts = np.diff(ts)
    pc = np.stack([np.diff(c['cpu%d' % i], axis=0) for i in range(ncpu)])
    pctot = np.maximum(pc[:, :, :8].sum(axis=2), 1)
    pc_busy = 100 * (1 - (pc[:, :, 3] + pc[:, :, 4]) / pctot)
    pc_iow = 100 * pc[:, :, 4] / pctot
    cpu = {'user': 100 * (dv[:, 0] + dv[:, 1]) / tot, 'system': 100 * dv[:, 2] / tot, 'irq': 100 * (dv[:, 5] + dv[:, 6]) / tot,
           'iowait': 100 * dv[:, 4] / tot, 'busy': 100 * (1 - (dv[:, 3] + dv[:, 4]) / tot), 'guest': 100 * dv[:, 8] / tot,
           'maxcore': pc_busy.max(axis=0), 'cores90': (pc_busy > 90).sum(axis=0), 'cores50': (pc_busy > 50).sum(axis=0),
           'maxcore_iow': pc_iow.max(axis=0)}
    st = B['stat']
    cpu['ctxt'] = np.diff(st['ctxt']) / np.diff(st['ts']); cpu['forks'] = np.diff(st['processes']) / np.diff(st['ts'])
    cpu['running'] = st['procs_running'][1:]; cpu['blocked'] = st['procs_blocked'][1:]; cpu['load1'] = B['loadavg']['l1'][1:]
    psi = {}
    for kind in ('cpu', 'io', 'memory'):
        p = B.get('psi_' + kind)
        for w in ('some', 'full'):
            if p is not None and w + '_total' in p:
                psi[kind + '_' + w] = np.diff(p[w + '_total']) / np.diff(p['ts']) / 1e4
    m = win(te, CH0, CH1); mj = win(te, JOB0, JOB1 + 6); mb = win(te, BASE0, BASE1)
    out['ncpu'] = ncpu
    out['t'] = L(te[m], 1); out['dt'] = L(dts[m], 1)
    out['cpu'] = {k: L(v[m], 2) for k, v in cpu.items()}
    out['psi'] = {k: L(v[m], 2) for k, v in psi.items()}
    out['percore'] = [L(pc_busy[i][m], 0) for i in range(ncpu)]

    def bj(v):
        return {'base_mean': R(v[mb].mean()), 'base_p95': R(np.percentile(v[mb], 95)), 'base_max': R(v[mb].max()),
                'job_mean': R(v[mj].mean()), 'job_max': R(v[mj].max())}
    out['cpu_tbl'] = {k: bj(v) for k, v in {**cpu, **{'psi_' + k: v for k, v in psi.items()}}.items()}
    # ---------------- memory
    mi = B['meminfo']; arc = B['zfs_arcstats']
    mem = {'MemAvailable': mi['MemAvailable'] / G, 'MemFree': mi['MemFree'] / G, 'Cached': mi['Cached'] / G, 'Buffers': mi['Buffers'] / G,
           'AnonPages': mi['AnonPages'] / G, 'Slab': mi['Slab'] / G, 'Dirty': mi['Dirty'] / 1024, 'Writeback': mi['Writeback'] / 1024,
           'ARC': np.interp(mi['ts'], arc['ts'], arc['size']) / 2 ** 30}
    mm = win(mi['ts'], CH0, CH1); mmj = win(mi['ts'], JOB0, JOB1 + 6); mmb = win(mi['ts'], BASE0, BASE1)
    out['mem_t'] = L(mi['ts'][mm], 1)
    out['mem'] = {k: L(v[mm], 2) for k, v in mem.items()}
    out['mem_tbl'] = {k: {'base_min': R(v[mmb].min()), 'base_max': R(v[mmb].max()), 'job_min': R(v[mmj].min()), 'job_max': R(v[mmj].max())} for k, v in mem.items()}
    out['mem_total_gib'] = R(mi['MemTotal'][0] / G)
    out['arc'] = {'c_max_gib': R(arc['c_max'][-1] / 2 ** 30), 'memory_throttle_job': delta(arc, 'memory_throttle_count', JOB0, JOB1)[0]}
    vm = B['vmstat']
    out['vmstat'] = {}
    for k in ('pgscan_kswapd', 'pgscan_direct', 'pgsteal_kswapd', 'pgsteal_direct', 'allocstall_normal', 'allocstall_movable',
              'pswpin', 'pswpout', 'oom_kill', 'pgmajfault', 'compact_stall'):
        if k in vm:
            jd, js = delta(vm, k, JOB0, JOB1); bd, bs = delta(vm, k, BASE0, BASE1)
            out['vmstat'][k] = {'job_per_s': R(jd / max(js, 1)), 'base_per_s': R(bd / max(bs, 1)), 'job_total': jd, 'base_total': bd}
    # ---------------- device names from the collect-info
    devmap, zvols = {}, {}
    if nc.get('lsdev') and os.path.exists(nc['lsdev']):
        for line in open(nc['lsdev'], errors='replace'):
            line = line.strip()
            mm_ = re.search(r'iscsi-iqn\.[^:]+:(pvc-[0-9a-f]{8})[^ ]*lun-1 -> .*/(sd[a-z]+)$', line)
            if mm_:
                devmap[mm_.group(2)] = {'vol': mm_.group(1), 'label': vol_label(vols, mm_.group(1))}
            mz = re.search(r'\s(\S+) -> \.\./\.\./(zd\d+)$', line)
            if mz:
                zvols[mz.group(2)] = mz.group(1)
    out['devmap'] = devmap
    out['nvme'] = nvmes(d)
    zmain = next((dev for dev, name in zvols.items() if name == 'vault'), None) or busiest_zvol(d)
    out['zvol'] = zmain
    out['zvol_names'] = zvols
    # ---------------- disks
    disks = {}
    for dev, x in B['disk'].items():
        t = x['ts']; v = x['v']
        if len(t) < 3: continue
        per = np.diff(v, axis=0); pt = np.diff(t); te_ = t[1:]
        ser = {'r_mb': per[:, 2] * 512 / 1e6 / pt, 'w_mb': per[:, 6] * 512 / 1e6 / pt, 'r_iops': per[:, 0] / pt, 'w_iops': per[:, 4] / pt,
               'r_await': np.where(per[:, 0] > 0, per[:, 3] / np.maximum(per[:, 0], 1), 0.0), 'w_await': np.where(per[:, 4] > 0, per[:, 7] / np.maximum(per[:, 4], 1), 0.0),
               'util': per[:, 9] / 10 / pt, 'aqu': per[:, 10] / 1000 / pt, 'inflight': v[1:, 8]}
        s = {}
        for nm, (a, b) in (('base', (BASE0, BASE1)), ('job', (JOB0 - 9, JOB1 + 6))):
            mk = win(t, a, b)
            if mk.sum() < 2: continue
            dd = v[mk][-1] - v[mk][0]; sp = t[mk][-1] - t[mk][0]; mk2 = win(te_, a + 1, b)
            if not mk2.any(): continue
            s[nm] = {'r_iops': R(dd[0] / sp, 1), 'w_iops': R(dd[4] / sp, 1), 'r_mb': R(dd[2] * 512 / 1e6 / sp), 'w_mb': R(dd[6] * 512 / 1e6 / sp),
                     'r_gb': R(dd[2] * 512 / 1e9), 'w_gb': R(dd[6] * 512 / 1e9), 'r_await': R(dd[3] / max(dd[0], 1)), 'w_await': R(dd[7] / max(dd[4], 1)),
                     'util': R(dd[9] / 10 / sp, 1), 'aqu': R(dd[10] / 1000 / sp), 'span': R(sp, 0),
                     'w_mb_max': R(ser['w_mb'][mk2].max()), 'r_mb_max': R(ser['r_mb'][mk2].max()), 'w_iops_max': R(ser['w_iops'][mk2].max(), 0), 'r_iops_max': R(ser['r_iops'][mk2].max(), 0),
                     'w_await_max': R(ser['w_await'][mk2].max()), 'r_await_max': R(ser['r_await'][mk2].max()), 'util_max': R(ser['util'][mk2].max(), 1),
                     'aqu_max': R(ser['aqu'][mk2].max()), 'inflight_max': R(ser['inflight'][mk2].max(), 0),
                     'w_await_max_t': R(float(te_[mk2][int(np.argmax(ser['w_await'][mk2]))]), 1), 'r_await_max_t': R(float(te_[mk2][int(np.argmax(ser['r_await'][mk2]))]), 1)}
        if 'base' not in s or 'job' not in s or (s['base']['r_iops'] + s['base']['w_iops'] < 0.05 and s['job']['w_iops'] < 0.05):
            continue
        mc = win(te_, CH0, CH1)
        disks[dev] = {'sum': s, 't': L(te_[mc], 1), **{k: L(val[mc], 3) for k, val in ser.items()}}
    out['disks'] = disks
    # ---------------- ZFS
    pl = pool_name(d)
    out['pool'] = pl
    tx = A['txgs']; fs = A['txgs_first_seen']; ids = sorted(tx)
    off = min(fs[i] - tx[i][1][0] / 1e9 for i in ids)       # kstat birth is ns since boot; anchor it on wall-clock
    rows = np.array([[i, tx[i][1][0] / 1e9 + off, tx[i][1][1], tx[i][1][3], tx[i][1][5], tx[i][1][6] / 1e9, tx[i][1][7] / 1e6, tx[i][1][8] / 1e6, tx[i][1][9] / 1e6]
                     for i in ids if tx[i][0] == 'C'])
    # columns: txg, birth, dirty bytes, written bytes, writes, open s, quiesce ms, wait ms, sync ms

    def txs(a, b):
        r = rows[(rows[:, 1] >= a) & (rows[:, 1] < b)]
        if not len(r):
            return None
        return {'n': int(len(r)), 'dirty_p50': R(np.median(r[:, 2]) / 1e6, 0), 'dirty_max': R(r[:, 2].max() / 1e6, 0), 'written_p50': R(np.median(r[:, 3]) / 1e6, 0),
                'written_max': R(r[:, 3].max() / 1e6, 0), 'written_sum_gb': R(r[:, 3].sum() / 1e9, 1), 'sync_p50': R(np.median(r[:, 8]), 0), 'sync_p95': R(np.percentile(r[:, 8], 95), 0),
                'sync_max': R(r[:, 8].max(), 0), 'open_p50': R(np.median(r[:, 5])), 'open_min': R(r[:, 5].min()), 'per_min': R(len(r) / ((b - a) / 60), 1)}
    # the longest purge copy on this node is the "peak" window
    peak = None
    for r in jobrows:
        dn = r['nodes'].get(nc['key'], {})
        if 'coal0' in dn and 'coal1' in dn and (peak is None or dn['coal1'] - dn['coal0'] > peak[1] - peak[0]):
            peak = (dn['coal0'], dn['coal1'], r['vol'])
    rc = rows[(rows[:, 1] >= CH0) & (rows[:, 1] < CH1)]
    out['txg'] = {'base': txs(BASE0, BASE1), 'job': txs(JOB0, max(JOB1 - 10, JOB0 + 20)), 't': L(rc[:, 1], 2), 'dirty_mb': L(rc[:, 2] / 1e6, 0), 'written_mb': L(rc[:, 3] / 1e6, 0),
                  'sync_ms': L(rc[:, 8], 0), 'open_s': L(rc[:, 5], 2), 'peak': txs(peak[0], peak[1]) if peak and peak[1] - peak[0] >= 5 else None,
                  'peak_window': [peak[0], peak[1]] if peak else None, 'peak_vol': peak[2] if peak else None}
    zh = A['zhist']; hts = np.array([x[0] for x in zh]); labels = zh[0][2]

    def lab2ns(l):
        for k, u in (('ns', 1), ('us', 1e3), ('ms', 1e6), ('s', 1e9)):
            if l.endswith(k): return float(l[:-len(k)]) * u
    ub = np.array([lab2ns(l) for l in labels])

    def hd(a, b):
        i0 = max(np.searchsorted(hts, a, 'right') - 1, 0); i1 = min(np.searchsorted(hts, b, 'left'), len(hts) - 1)
        h = zh[i1][1] - zh[i0][1]; res = {'from': float(hts[i0]), 'to': float(hts[i1])}
        for j, cn in enumerate(['total_r', 'total_w', 'disk_r', 'disk_w', 'syncq_r', 'syncq_w', 'asyncq_r', 'asyncq_w']):
            hc = h[:, j]; cs = np.cumsum(hc); n = int(cs[-1])
            pq = lambda q: float(ub[np.searchsorted(cs, q * n)]) / 1e6
            nz = np.nonzero(hc)[0]
            res[cn] = {'n': n, 'p50': R(pq(.5), 3) if n else None, 'p99': R(pq(.99), 3) if n else None, 'p999': R(pq(.999), 3) if n else None,
                       'max': R(float(ub[nz[-1]]) / 1e6, 3) if len(nz) else None, 'ge16ms': int(hc[ub >= 16e6].sum()), 'ge134ms': int(hc[ub >= 134e6].sum()), 'ge1s': int(hc[ub >= 1e9].sum())}
        return res
    out['zhist'] = {'base': hd(BASE0, BASE1), 'job': hd(JOB0, JOB1)}
    zc = ['alloc', 'free', 'ops_r', 'ops_w', 'bw_r', 'bw_w', 'total_wait_r', 'total_wait_w', 'disk_wait_r', 'disk_wait_w', 'syncq_wait_r', 'syncq_wait_w', 'asyncq_wait_r', 'asyncq_wait_w',
          'scrub_wait', 'trim_wait', 'rebuild_wait', 'syncq_r_pend', 'syncq_r_activ', 'syncq_w_pend', 'syncq_w_activ', 'asyncq_r_pend', 'asyncq_r_activ', 'asyncq_w_pend', 'asyncq_w_activ',
          'scrubq_pend', 'scrubq_activ', 'trimq_pend', 'trimq_activ', 'rebuildq_pend', 'rebuildq_activ']
    ix = {k: i for i, k in enumerate(zc)}
    qs = []; qmax_base = defaultdict(int); last_pool = None
    for t_, rws, err in A['ziostat']:
        p = rws.get(pl) if pl else None
        if p is None: continue
        last_pool = p
        if BASE0 <= t_ < BASE1:
            for k in zc[17:25]: qmax_base[k] = max(qmax_base[k], p[ix[k]])
        if JOB0 - 35 <= t_ <= JOB1 + 35:
            qs.append({'t': t_, **{k: p[ix[k]] for k in zc[17:25]}, 'alloc_tb': R(p[0] / 1e12, 3)})
    out['zqueue'] = {'samples': qs, 'base_max': dict(qmax_base), 'n_base': sum(1 for x in A['ziostat'] if BASE0 <= x[0] < BASE1),
                     'since_boot': {k: last_pool[ix[k]] for k in ('total_wait_r', 'total_wait_w', 'disk_wait_r', 'disk_wait_w', 'syncq_wait_w', 'asyncq_wait_w', 'trim_wait')} if last_pool else {}}
    z = B['zfs_zil']; dm = B['zfs_dmu_tx']; io = B.get('zfs_%s_iostats' % pl)
    TH = ('dmu_tx_delay', 'dmu_tx_dirty_throttle', 'dmu_tx_dirty_delay', 'dmu_tx_dirty_over_max', 'dmu_tx_wrlog_delay', 'dmu_tx_memory_reserve', 'dmu_tx_memory_reclaim', 'dmu_tx_error', 'dmu_tx_suspended')
    zz = {}
    for nm, (a, b) in (('base', (BASE0, BASE1)), ('job', (JOB0, JOB1))):
        cnt, sp = delta(z, 'zil_commit_count', a, b); sp = max(sp, 1)
        ma = win(arc['ts'], a, b)
        zz[nm] = {'zil_commits_s': R(cnt / sp, 1), 'zil_gb': R(delta(z, 'zil_itx_metaslab_normal_bytes', a, b)[0] / 1e9),
                  'arc_write_gb': R(delta(io, 'arc_write_bytes', a, b)[0] / 1e9) if io is not None else None,
                  'arc_read_gb': R(delta(io, 'arc_read_bytes', a, b)[0] / 1e9) if io is not None else None, 'span': R(sp, 0),
                  'tx_assigned_s': R(delta(dm, 'dmu_tx_assigned', a, b)[0] / sp, 0), 'throttle': {k: delta(dm, k, a, b)[0] for k in TH if k in dm},
                  'arc_hits': delta(arc, 'hits', a, b)[0], 'arc_misses': delta(arc, 'misses', a, b)[0],
                  'arc_min_gib': R(arc['size'][ma].min() / 2 ** 30), 'arc_max_gib': R(arc['size'][ma].max() / 2 ** 30)}
        zz[nm]['objset'] = {o['dataset']: {'written_gb': R(delta(o, 'nwritten', a, b)[0] / 1e9), 'read_gb': R(delta(o, 'nread', a, b)[0] / 1e9),
                                            'written_mb_s': R(delta(o, 'nwritten', a, b)[0] / 1e6 / sp), 'writes_s': R(delta(o, 'writes', a, b)[0] / sp, 0)} for o in B['objset'].values()}
    TL = ('dmu_tx_dirty_delay', 'dmu_tx_wrlog_delay', 'dmu_tx_dirty_over_max', 'dmu_tx_delay', 'dmu_tx_dirty_throttle')
    zz['lifetime_throttle'] = {k: float(dm[k][-1]) for k in TL if k in dm}
    ldm = lite['B']['zfs_dmu_tx']
    zz['capture_throttle'] = {k: float(ldm[k][-1] - ldm[k][0]) for k in TL if k in ldm}
    out['zfs'] = zz
    zrows = A['zstatus'][-1][1] if A['zstatus'] else {}
    out['zstatus'] = {'rows': zrows, 'scan': A['zstatus'][-1][2] if A['zstatus'] else [], 'n': len(lite['A']['zstatus']),
                      'all_clean': all(all(v[1] == 0 and v[2] == 0 and v[3] == 0 and v[4] <= 0 and v[0] == 'ONLINE' for v in x[1].values()) for x in lite['A']['zstatus'])}
    # ---------------- processes (A samples: ps and /proc/*/io, every third interval)
    ps = A['ps']; pio = A['procio']; pts = np.array([x[0] for x in ps]); its = np.array([x[0] for x in pio])

    def pick(lst, tsx, a, b):
        return lst[max(np.searchsorted(tsx, a, 'right') - 1, 0)], lst[min(np.searchsorted(tsx, b, 'left'), len(tsx) - 1)]

    def procs(a, b):
        pa, pb = pick(ps, pts, a, b); ia, ib = pick(pio, its, a, b); span = max(pb[0] - pa[0], 1)
        cpu_ = defaultdict(float); rss = defaultdict(float); n = defaultdict(int)
        for pid, (r, t_, cm) in pb[1].items():
            g = group(cm); n[g] += 1; rss[g] += r
            # same pid and same group at both ends (kernel worker names change with their current work)
            if pid in pa[1] and group(pa[1][pid][2]) == g and t_ >= pa[1][pid][1]: cpu_[g] += t_ - pa[1][pid][1]
        cmd_of = {pid: cm for pid, (r, t_, cm) in pb[1].items()}
        rd = defaultdict(float); wr = defaultdict(float)
        for pid, v in ib[1].items():
            if pid in ia[1]:
                g = group(cmd_of.get(pid, '[' + v[7] + ']'))
                rd[g] += v[4] - ia[1][pid][4]; wr[g] += v[5] - ia[1][pid][5]
        return {'from': pa[0], 'to': pb[0], 'span': span, 'cpu': {g: R(v / span, 3) for g, v in cpu_.items()}, 'n': dict(n), 'rss_gb': {g: R(v / G, 2) for g, v in rss.items()},
                'io_span': max(ib[0] - ia[0], 1), 'read_gb': {g: R(v / 1e9, 3) for g, v in rd.items()}, 'write_gb': {g: R(v / 1e9, 3) for g, v in wr.items()}}
    out['procs'] = {'job': procs(JOB0, JOB1), 'base': procs(BASE0, BASE1)}
    # copy volume per Longhorn volume: bytes written by its sync-agent across the job
    copy = {}
    pa_, pb_ = pick(pio, its, JOB0, JOB1)
    cmd_of = {pid: cm for pid, (r, t_, cm) in pick(ps, pts, JOB0, JOB1)[1][1].items()}
    for pid, v in pb_[1].items():
        cm = cmd_of.get(pid, '')
        if pid in pa_[1] and 'longhorn' in cm and ' sync-agent ' in cm:
            mv = re.search(r'(pvc-[0-9a-f]{8})', cm)
            if mv:
                copy[mv.group(1)] = copy.get(mv.group(1), 0.0) + (v[5] - pa_[1][pid][5]) / 1e9
    out['copy_gb'] = {k: R(v, 3) for k, v in copy.items()}
    # ---------------- QEMU
    q = {}
    for key, s in B['pid'].items():
        pid, kind = key.split('/')
        if kind != 'stat' or not str(B['pidcomm'].get(int(pid), '')).startswith(('qemu-kvm', 'qemu-system')): continue
        name = next((vm_name(cm) for pid2, (r, t_, cm) in ps[-1][1].items() if pid2 == int(pid)), '?')
        e = {'name': name}
        for nm, (a, b) in (('base', (BASE0, BASE1)), ('job', (JOB0, JOB1))):
            cu, sp = delta(s, 'utime', a, b); cs, _ = delta(s, 'stime', a, b); cg, _ = delta(s, 'guest_time', a, b)
            if sp <= 0: continue
            ss = B['pid'].get(pid + '/schedstat'); w = delta(ss, 'wait_ns', a, b)[0] / 1e6 / sp if ss is not None else None
            tk = B['tid']; kk = [i for i, k in enumerate(tk['keys']) if tuple(k) == (int(pid), 'vcpu')]
            if kk:
                e['vcpus'] = int(np.nan_to_num(tk['v'][win(tk['ts'], a, b)][-1, kk[0], 2]))
            e[nm] = {'cores': R((cu + cs) / 100 / sp), 'guest': R(cg / 100 / sp), 'sys': R(cs / 100 / sp), 'runq_wait_ms_s': R(w)}
        if 'base' not in e or 'job' not in e: continue
        e['rss_gb'] = R(s['rss_pages'][-1] * 4096 / 2 ** 30, 1); e['threads'] = int(s['threads'][-1])
        q[pid] = e
    out['qemu'] = q
    # ---------------- cgroups (v1: cpu.stat holds throttling only; memory.stat)
    podname = {}
    if nc.get('pods_dir') and os.path.isdir(nc['pods_dir']):
        for dname in os.listdir(nc['pods_dir']):
            p = dname.rsplit('_', 1)
            if len(p) == 2 and re.fullmatch(r'[0-9a-f-]{36}', p[1]):
                podname[p[1]] = p[0].split('_', 1)
    thr = defaultdict(lambda: {'base_s': 0.0, 'job_s': 0.0, 'base_n': 0, 'job_n': 0, 'base_periods': 0, 'job_periods': 0})
    for path, s in B['cgcpu'].items():
        if 'nr_throttled' not in s: continue
        mp = re.search(r'pod([0-9a-f-]{36})/', path + '/')
        if not mp or path.endswith(mp.group(1)): continue   # container level only
        for nm, (a, b) in (('base', (BASE0, BASE1)), ('job', (JOB0, JOB1))):
            thr[mp.group(1)][nm + '_s'] += delta(s, 'throttled_time', a, b)[0] / 1e9; thr[mp.group(1)][nm + '_n'] += delta(s, 'nr_throttled', a, b)[0]
            thr[mp.group(1)][nm + '_periods'] += delta(s, 'nr_periods', a, b)[0]
    out['cg_cpu'] = {'n_cgroups': len(B['cgcpu']), 'with_quota': sum(1 for v in thr.values() if v['base_periods'] > 0),
                     'throttled': [{'pod': '/'.join(podname.get(u, ['?', u[:8]])), **{k: R(x, 2) for k, x in v.items()}} for u, v in thr.items() if v['base_n'] > 0 or v['job_n'] > 0]}
    cgm = []
    for path, s in B['cgmem'].items():
        mp = re.search(r'pod([0-9a-f-]{36})$', path)
        if not mp and path not in ('', 'kubepods', 'eve', 'eve/services', 'eve/containerd', 'kubepods/burstable', 'kubepods/besteffort'): continue
        if 'total_rss' not in s: continue
        mk = win(s['ts'], JOB0 - 12, JOB1 + 6)
        if mk.sum() < 2: continue
        nm = '/'.join(podname.get(mp.group(1), ['?', mp.group(1)[:8]])) if mp else ('(root: whole node)' if path == '' else path)
        f = lambda k, mk_=mk: s[k][mk_] / 2 ** 30
        cgm.append({'name': nm, 'pod': bool(mp), 'rss_gib': R(f('total_rss')[0]), 'rss_range_mib': R((f('total_rss').max() - f('total_rss').min()) * 1024, 1),
                    'cache_gib': R(f('total_cache')[0]), 'cache_range_mib': R((f('total_cache').max() - f('total_cache').min()) * 1024, 1),
                    'dirty_max_mib': R(f('total_dirty').max() * 1024, 1), 'majfault_job': delta(s, 'total_pgmajfault', JOB0 - 12, JOB1 + 6)[0]})
    out['cg_mem'] = sorted(cgm, key=lambda r: -(r['rss_gib'] + r['cache_gib']))
    out['cg_mem_n'] = len(B['cgmem'])
    # ---------------- network (errors and drops only matter here)
    nd = A['netdev']; nts = np.array([x[0] for x in nd]); net = {}
    for nm, (a, b) in (('base', (BASE0, BASE1)), ('job', (JOB0, JOB1))):
        x0, x1 = pick(nd, nts, a, b); sp = max(x1[0] - x0[0], 1); rws = []
        for dev, v in x1[1].items():
            if dev in x0[1]:
                w = x0[1][dev]
                rws.append({'dev': dev, 'rx_mb_s': R((v[0] - w[0]) / sp / 1e6), 'tx_mb_s': R((v[4] - w[4]) / sp / 1e6), 'rx_err': v[2] - w[2], 'rx_drop': v[3] - w[3], 'tx_err': v[6] - w[6], 'tx_drop': v[7] - w[7]})
        net[nm] = {'span': sp, 'top': sorted(rws, key=lambda r: -(r['rx_mb_s'] + r['tx_mb_s']))[:6], 'errs': [r for r in rws if r['rx_err'] or r['rx_drop'] or r['tx_err'] or r['tx_drop']]}
    out['net'] = net
    # ---------------- SMART (lite extraction = the whole capture)
    sm = {}
    for dev, lst in sorted(lite['A']['smart'].items()):
        lst = [x for x in lst if x[1]]
        if not lst: continue
        first, last = lst[0][1], lst[-1][1]
        jw = [x for x in lst if JOB0 - 20 <= x[0] <= JOB1 + 45]
        keys = [k for k in last if isinstance(last[k], int)]
        tt = np.array([x[0] for x in lst]); tv = np.array([x[1].get('Temperature', np.nan) for x in lst], dtype=float)
        b0 = np.floor(tt[0] / 300) * 300; bt = []; bv = []
        while b0 < tt[-1]:
            mk = (tt >= b0) & (tt < b0 + 300)
            if mk.any() and not np.all(np.isnan(tv[mk])): bt.append(b0 + 150); bv.append(float(np.nanmax(tv[mk])))
            b0 += 300
        sm[dev] = {'model': last.get('Model Number'), 'serial': last.get('Serial Number'), 'fw': last.get('Firmware Version'), 'health': last.get('health'), 'error_log': last.get('error_log'),
                   'n': len(lst), 'from': lst[0][0], 'to': lst[-1][0],
                   'first': {k: first.get(k) for k in keys}, 'last': {k: last.get(k) for k in keys}, 'min': {k: min(x[1][k] for x in lst if k in x[1]) for k in keys}, 'max': {k: max(x[1][k] for x in lst if k in x[1]) for k in keys},
                   'job_delta': {k: (jw[-1][1].get(k, 0) - jw[0][1].get(k, 0)) if len(jw) > 1 else 0 for k in keys},
                   'temp_job': [x[1].get('Temperature') for x in jw if x[1].get('Temperature') is not None], 'temp_t': bt, 'temp_max5': bv}
    out['smart'] = sm
    # ---------------- overview of the whole capture (lite)
    lb = lite['B']; lc = lb['cpu']; lts = lc['ts']; ldv = np.diff(lc['cpu'], axis=0); ltot = ldv[:, :8].sum(axis=1)
    lbusy = 100 * (1 - (ldv[:, 3] + ldv[:, 4]) / ltot)
    nv0 = nvmes(lite)[0] if nvmes(lite) else None
    ov = {'from': float(lts[0]), 'to': float(lts[-1]), 'samples': int(len(lts)), 'max_gap_s': R(float(np.diff(lts).max()), 1), 'median_dt': R(float(np.median(np.diff(lts))), 1), 'nvme': nv0}
    if nv0:
        x = lb['disk'][nv0]; nw = np.interp(lts[1:], x['ts'][1:], np.diff(x['v'][:, 6]) * 512 / 1e6 / np.diff(x['ts']))
        b0 = np.floor(lts[1] / 120) * 120; ot = []; onw = []; obusy = []
        while b0 < lts[-1]:
            mk = (lts[1:] >= b0) & (lts[1:] < b0 + 120)
            if mk.any():
                ot.append(b0 + 60); onw.append(R(nw[mk].max(), 1)); obusy.append(R(lbusy[mk].max(), 1))
            b0 += 120
        ov.update({'t': ot, 'nvme_w_mb_max': onw, 'busy_max': obusy, 'nvme_w_base_mb': R(float(np.median(nw)), 1)})
    out['overview'] = ov
    # ---------------- VM pauses recorded as kube events
    pauses = []
    if nc.get('events') and os.path.exists(nc['events']):
        for line in open(nc['events'], errors='replace'):
            if 'IOerror' in line or 'Paused due to IO error' in line:
                try:
                    t = T(line.split()[0])
                except ValueError:
                    continue
                if JOB0 - 60 <= t <= CH1:
                    f = line.split(None, 5)
                    pauses.append({'t': t, 'object': app_of(f[4]).upper() if len(f) > 4 else '?', 'msg': f[5].strip() if len(f) > 5 else ''})
    out['pauses'] = pauses
    out['events_available'] = bool(nc.get('events') and os.path.exists(nc['events']))
    return out


# ------------------------------------------------------------------------------------------------ cluster-level
def cron_field(expr, lo, hi):
    vals = set()
    for part in expr.split(','):
        step = 1
        if '/' in part:
            part, s = part.split('/'); step = int(s)
        if part in ('*', ''):
            a, b = lo, hi
        elif '-' in part:
            a, b = (int(x) for x in part.split('-'))
        else:
            a = b = int(part)
            if step > 1: b = hi
        vals.update(range(a, b + 1, step))
    return vals


def cron_match(expr, t):
    """Does a 5-field cron expression fire at the minute of unix time t (UTC)?"""
    try:
        mi, ho, dom, mon, dow = expr.split()
        d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
        ok = d.minute in cron_field(mi, 0, 59) and d.hour in cron_field(ho, 0, 23) and d.month in cron_field(mon, 1, 12)
        dom_ok = d.day in cron_field(dom, 1, 31); dow_ok = (d.isoweekday() % 7) in {x % 7 for x in cron_field(dow, 0, 7)}
        if dom != '*' and dow != '*':
            return ok and (dom_ok or dow_ok)
        return ok and dom_ok and dow_ok
    except (ValueError, IndexError):
        return None


def bundle_date(path):
    m = re.search(r'(\d{4}-\d\d-\d\d)T\d\d-\d\d-\d\d', os.path.basename(path))
    return m.group(1) if m else os.path.basename(path)


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    cfg = json.load(open(sys.argv[1]))
    W = cfg['windows']; vols = cfg.get('volumes', {})
    j = json.load(open(cfg['jobtl']))
    rows = j['rows']
    for r in rows:
        r['label'] = vol_label(vols, r['vol'])
    res = {'title': cfg.get('title'), 'subtitle': cfg.get('subtitle', ''), 'night': cfg['night'], 'job_hour': cfg.get('job_hour', 0), 'windows': W, 'vols': vols,
           'node_order': [n['key'] for n in cfg['nodes']], 'node_labels': {n['key']: {'label': n['label'], 'short': n.get('short', n['key'])} for n in cfg['nodes']},
           'nodes': {}, 'job': rows}
    for n in cfg['nodes']:
        res['nodes'][n['key']] = node_data(n, W, vols, rows)
    allt = [x for r in rows for d_ in r['nodes'].values() for x in d_.values()]
    res['job_span'] = [min(allt), max(allt)] if allt else list(W['job'])
    res['timeouts'] = sorted([{'t': t, 'vol': r['vol'], 'label': r['label'], 'msg': msg} for r in rows for t, kind, msg in r['timeouts'] if kind == 'rw_timeout'], key=lambda x: x['t'])
    # ---- Longhorn configuration from the newest support bundle
    bundle = json.load(open(cfg['bundle'])) if cfg.get('bundle') else None
    timeout_s = 8
    if bundle:
        try:
            timeout_s = int(bundle['settings'].get('engine-replica-timeout') or 8)
        except ValueError:
            pass
        cron = bundle['settings'].get('snapshot-data-integrity-cronjob')
        res['bundle'] = {'jobs': bundle['jobs'], 'settings': bundle['settings'], 'checksum_cron': cron, 'checksum_mode': bundle['settings'].get('snapshot-data-integrity'),
                         'checksum_due': cron_match(cron, W['job'][0]) if cron else None, 'n_volumes': len(bundle['volumes'])}
    res['timeout_s'] = timeout_s
    # ---- history across the nights in the logs
    hist = json.load(open(cfg['foldhist']))
    hv = cfg.get('history_volume')
    if not hv:
        best = defaultdict(float)
        for r in hist:
            for v, x in r['copy_s'].items():
                best[v] = max(best[v], x)
        hv = max(best, key=best.get) if best else None
    else:
        hv = next((v for r in hist for v in r['copy_s'] if v.startswith(hv)), hv)
    first_seen = {}
    for r in hist:
        for n in r['nodes']:
            first_seen.setdefault(n, r['date'])
    complete_from = max(first_seen.values()) if first_seen else None
    lk_to = lk_no = to_no = 0
    for r in hist:
        if complete_from and r['date'] < complete_from: continue
        for v in set(v for vs in r['nodes'].values() for v in vs) | set(x for x in r['timeouts'] if x != '?'):
            lk = max((r['nodes'].get(n, {}).get(v, {}).get('lock_s', 0) for n in r['nodes']), default=0)
            t_ = v in r['timeouts']
            if lk >= timeout_s and t_: lk_to += 1
            elif lk >= timeout_s: lk_no += 1
            elif t_: to_no += 1
    wd = defaultdict(list)
    for r in hist:
        wd[r['dow']].append(r['copy_s'].get(hv, 0.0))
    res['history'] = {'rows': hist, 'volume': hv, 'volume_label': vol_label(vols, hv) if hv else None, 'node_first_night': first_seen, 'complete_from': complete_from,
                      'lock_and_timeout': lk_to, 'lock_no_timeout': lk_no, 'timeout_no_lock': to_no,
                      'by_weekday': {d: {'n': len(v), 'median': R(float(np.median(v)), 1), 'max': R(max(v), 1)} for d, v in wd.items()}}
    # ---- copy rate where the amount of data is known
    cal = []
    retain = next((jb['retain'] for jb in (bundle['jobs'] if bundle else []) if jb['task'] == 'snapshot' and jb['retain'] > 0), None)
    res['retain'] = retain
    byday = {r['date']: r for r in hist}
    if hv and retain:
        seen = set()
        for bp in cfg.get('bundles', []):
            b = json.load(open(bp))
            snaps = [s for s in b['snapshots'].get(next((v for v in b['snapshots'] if v.startswith(hv)), ''), []) if s['user'] and not s['removed']]
            for s in snaps[1:]:                      # the oldest one is the merged base, not one day of data
                try:
                    created = dt.datetime.strptime(s['created'][:10], '%Y-%m-%d')
                except ValueError:
                    continue
                night = (created + dt.timedelta(days=retain - 1)).strftime('%Y-%m-%d')
                r = byday.get(night)
                if not r or (night, s['name']) in seen: continue
                seen.add((night, s['name']))
                per = {n: r['nodes'].get(n, {}).get(hv, {}).get('copy_s') for n in r['nodes']}
                secs = [x for x in per.values() if x]
                if secs and s['size'] > 0:
                    cal.append({'night': night, 'written_on': (created - dt.timedelta(days=1)).strftime('%Y-%m-%d'), 'size_gb': R(s['size'] / 1e9), 'copy_s': per,
                                'rate_gb_s': R(s['size'] / 1e9 / max(secs), 2), 'source': 'snapshot size in the support bundle of ' + bundle_date(bp)})
    if hv:
        gb = max((res['nodes'][n]['copy_gb'].get(hv, 0) for n in res['nodes']), default=0)
        per = {}
        for r in rows:
            if r['vol'] == hv:
                per = {n: (d_['coal1'] - d_['coal0']) for n, d_ in r['nodes'].items() if 'coal0' in d_ and 'coal1' in d_}
        if gb > 0 and per:
            nd = dt.datetime.strptime(cfg['night'], '%Y-%m-%d')
            cal.append({'night': cfg['night'], 'written_on': (nd - dt.timedelta(days=retain)).strftime('%Y-%m-%d') if retain else None, 'size_gb': R(gb), 'copy_s': {k: R(v, 1) for k, v in per.items()},
                        'rate_gb_s': R(gb / max(per.values()), 2), 'source': 'msu per-process I/O'})
    res['calibration'] = sorted(cal, key=lambda c: c['night'])
    with open(sys.argv[2], 'w') as fh:
        json.dump(res, fh)
    print('wrote', sys.argv[2], os.path.getsize(sys.argv[2]), 'bytes')


if __name__ == '__main__':
    main()
