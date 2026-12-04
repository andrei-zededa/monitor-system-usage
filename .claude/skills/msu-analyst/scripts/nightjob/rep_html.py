#!/usr/bin/env python3
"""Render the nightly-job report: one self-contained HTML file.

    rep_html.py <report.json> <out.html> [notes.html]

<report.json> comes from rep_data.py. Everything the script writes itself is a measurement or a statement
computed from one; it draws no conclusions. Interpretation belongs to the analyst and goes into the optional
notes file, which is cut into blocks by marker lines:

    <!-- section: summary -->      appended to the summary box
    <!-- section: job -->          appended to "What ran"
    ...                            scope, history, cpu, mem, disk, zfs, smart, other, limits, next

Each block is HTML and is inserted as written.
"""
import datetime as dt
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rep_svg import (esc, num, hms, hm, dhm, nice, line_chart, legend, heatmap, scale_legend, hbars, columns, gantt, xticks_hours)  # noqa: E402

if len(sys.argv) < 3:
    raise SystemExit(__doc__)
D = json.load(open(sys.argv[1])); OUT = sys.argv[2]
NOTES = {}
if len(sys.argv) > 3 and sys.argv[3] and os.path.exists(sys.argv[3]):
    cur = None
    for line in open(sys.argv[3], errors='replace'):
        m = re.match(r'\s*<!--\s*section:\s*([a-z]+)\s*-->', line)
        if m:
            cur = m.group(1); NOTES.setdefault(cur, [])
        elif cur:
            NOTES[cur].append(line)
    NOTES = {k: ''.join(v).strip() for k, v in NOTES.items()}

KEYS = D['node_order']
N = D['nodes']
LAB = {k: D['node_labels'][k]['label'] for k in KEYS}
SHORT = {k: D['node_labels'][k]['short'] for k in KEYS}
NODES = [(k, LAB[k], N[k]) for k in KEYS]
CH0, CH1 = D['windows']['chart']; JOB0, JOB1 = D['windows']['job']; B0, B1 = D['windows']['base']
VOLS = D['vols']; job = D['job']; H = D['history']; HIST = H['rows']; TMO = D['timeout_s']
JS, JE = D['job_span']
BAND = (JS, JE)
UTC = dt.timezone.utc
day = lambda t, f='%A %-d %B %Y': dt.datetime.fromtimestamp(t, UTC).strftime(f)
nice_date = lambda s: dt.datetime.strptime(s, '%Y-%m-%d').strftime('%-d %B') if s else '?'
E = lambda s: esc(str(s))
S = []


def vlabel(v):
    if v in VOLS:
        return VOLS[v]
    best = max((k for k in VOLS if v.startswith(k)), key=len, default='')
    return VOLS[best] if best else v


def join_and(items):
    items = [str(x) for x in items]
    return items[0] if len(items) == 1 else (', '.join(items[:-1]) + ' and ' + items[-1]) if items else ''


def per_node(fn, unit=''):
    """'A on Node 1 and B on Node 2', or just 'A on every node' when the formatted values agree."""
    vals = [(fn(n), lab) for _, lab, n in NODES]
    if len(vals) > 1 and len({v for v, _ in vals}) == 1:
        return f'{vals[0][0]}{unit} on every node'
    return join_and(f'{v}{unit} on {lab}' for v, lab in vals)


def note(section):
    return f'<div class="notes">{NOTES[section]}</div>' if NOTES.get(section) else ''


def tbl(head, rows, cls='dt', caption=None, foot=None):
    h = ''.join(f'<th{" class=n" if c.startswith(">") else ""}>{esc(c.lstrip(">"))}</th>' for c in head)
    body = []
    for r in rows:
        tds = [f'<td{" class=n" if hd.startswith(">") else ""}>{c if isinstance(c, str) else num(c)}</td>' for c, hd in zip(r, head)]
        body.append('<tr>' + ''.join(tds) + '</tr>')
    cap = f'<caption>{caption}</caption>' if caption else ''
    ft = f'<div class="tfoot">{foot}</div>' if foot else ''
    return f'<div class="tw"><table class="{cls}">{cap}<thead><tr>{h}</tr></thead><tbody>{"".join(body)}</tbody></table></div>{ft}'


def fig(caption, body, leg='', note_=''):
    return f'<figure><figcaption>{caption}</figcaption>{leg}<div class="grid2">{body}</div>{("<p class=note>" + note_ + "</p>") if note_ else ""}</figure>'


def figw(caption, body, leg='', note_=''):
    return f'<figure><figcaption>{caption}</figcaption>{leg}{body}{("<p class=note>" + note_ + "</p>") if note_ else ""}</figure>'


FIG = [0]


def fno():
    FIG[0] += 1
    return f'Figure {FIG[0]}.'


def common_max(fn, floor=1.0):
    """One y-axis top for all node panels of a figure, so they compare by eye."""
    m = max([floor] + [fn(n) for _, _, n in NODES])
    return nice(m)[1]


dur = lambda d_, a, b: (d_[b] - d_[a]) if a in d_ and b in d_ else None
nv0 = lambda n: n['nvme'][0] if n['nvme'] else None
nvsum = lambda n, w: n['disks'][nv0(n)]['sum'][w]
zdsum = lambda n, w: n['disks'][n['zvol']]['sum'][w]
copy_total = lambda n: sum(n['copy_gb'].values())


def busy_cpus(n):
    """Mean number of busy CPUs over the ps sampling window of the job, from /proc/stat."""
    f, t = n['procs']['job']['from'], n['procs']['job']['to']
    sel = [(v, d_) for tt, v, d_ in zip(n['t'], n['cpu']['busy'], n['dt']) if f < tt <= t + 5]
    return sum(v * d_ for v, d_ in sel) / max(sum(d_ for _, d_ in sel), 1) * n['ncpu'] / 100


# ---------------------------------------------------------------- facts shared by several sections
locks = sorted(((dur(r['nodes'].get(k, {}), 'lock0', 'purge1') or 0, dur(r['nodes'].get(k, {}), 'lock0', 'link0') or 0, r['label'], k, r['vol'])
                for r in job for k in KEYS), reverse=True)
LOCKMAX = locks[0] if locks else (0, 0, '?', KEYS[0], '?')
copies = sorted(((dur(r['nodes'].get(k, {}), 'coal0', 'coal1') or 0, r['label'], k, r['vol']) for r in job for k in KEYS), reverse=True)
COPYMAX = copies[0] if copies else (0, '?', KEYS[0], '?')
copy_starts = [r['nodes'][k]['coal0'] for r in job for k in KEYS if 'coal0' in r['nodes'].get(k, {})]
copy_ends = [r['nodes'][k]['coal1'] for r in job for k in KEYS if 'coal1' in r['nodes'].get(k, {})]
timeouts = D['timeouts']
tmo_vols = list(dict.fromkeys(t['label'] for t in timeouts))
pauses = sorted((p for _, _, n in NODES for p in n['pauses']), key=lambda p: p['t'])
events_known = all(n['events_available'] for _, _, n in NODES)
# the slowest Longhorn device (what a VM sees)
lat = []
for k, lab_, n in NODES:
    for dev, info in n['devmap'].items():
        dd = n['disks'].get(dev)
        if dd and 'job' in dd['sum'] and dd['sum']['job']['w_iops'] >= 0.05:
            lat.append((dd['sum']['job']['w_await_max'], info['label'], k, dev, info['vol']))
lat.sort(reverse=True)
drives = [(lab_, dev, n['smart'][dev]) for _, lab_, n in NODES for dev in sorted(n['smart'])]
hist_nights_tmo = [r for r in HIST if [x for x in r['timeouts'] if x != '?']]

# ================================================================ header and summary
title = D.get('title') or f"Nightly Longhorn job, {day(JOB0, '%-d %B %Y')}: resource usage"
S.append(f'<header><h1>{E(title)}</h1><p class="meta">{E(D.get("subtitle", ""))} All times are UTC.</p></header>')
lead = [f"The msu captures cover the Longhorn snapshot job of {day(JOB0)}. It ran from {hms(JS)} to {hms(JE)} UTC ({num(JE - JS, 0)} s) over {len(job)} volumes."]
lead.append("The engines logged no replica R/W timeout in that hour." if not timeouts else
            f"The engines logged replica R/W timeouts on {len(tmo_vols)} volume{'s' if len(tmo_vols) != 1 else ''}: {E(join_and(tmo_vols))}.")
if events_known:
    lead.append("No VM was paused for an I/O error." if not pauses else
                f"{len(pauses)} VM pause{'s' if len(pauses) != 1 else ''} for an I/O error {'were' if len(pauses) != 1 else 'was'} recorded ({E(join_and(sorted({p['object'] for p in pauses})))}).")
bul = []
b = D.get('bundle')
if b:
    jobs = '; '.join(f"<code>{E(j['name'])}</code> ({E(j['task'])}, cron <code>{E(j['cron'])}</code>, retain {j['retain']})" for j in b['jobs']) or 'none'
    backup = [j['name'] for j in b['jobs'] if 'backup' in j['task']]
    due = {True: 'was due at the start of this job', False: 'was not due that night', None: 'could not be evaluated'}[b['checksum_due']]
    bul.append(f"<b>Jobs:</b> Longhorn recurring jobs on the cluster: {jobs}. {'No backup job is configured.' if not backup else 'Backup jobs: ' + E(join_and(backup)) + '.'}"
               + (f" The snapshot checksum pass (<code>{E(b['checksum_cron'])}</code>) {due}." if b.get('checksum_cron') else ''))
else:
    bul.append("<b>Jobs:</b> no Longhorn support bundle was found in the collect-info, so the job configuration is not shown; the steps below come from the instance-manager logs.")
if copy_starts and copy_ends:
    bul.append(f"<b>Disk:</b> the purge copied {per_node(lambda n: num(copy_total(n), 0), ' GB')} between {hms(min(copy_starts))} and {hms(max(copy_ends))}. "
               f"Peak NVMe write rate per drive: {per_node(lambda n: num(nvsum(n, 'job')['w_mb_max'], 0), ' MB/s')}; median over the whole capture: {per_node(lambda n: num(n['overview'].get('nvme_w_base_mb'), 0), ' MB/s')}. "
               f"Utilisation of the Longhorn zvol in its busiest interval: {per_node(lambda n: num(zdsum(n, 'job')['util_max'], 0), ' %')}.")
thr_job = sum(sum(n['zfs']['job']['throttle'].values()) for _, _, n in NODES)
clean = all(n['zstatus']['all_clean'] for _, _, n in NODES)
txw = lambda n: n['txg']['peak'] or n['txg']['job']
bul.append(f"<b>NVMe and ZFS:</b> NVMe write latency, baseline hour and job: {per_node(lambda n: f'''{num(nvsum(n, 'base')['w_await'], 2)} and {num(nvsum(n, 'job')['w_await'], 2)} ms''')}. "
           f"ZFS counted {num(thr_job, 0)} write-throttle event{'s' if thr_job != 1 else ''} during the job. "
           + (f"Transaction groups per minute, baseline hour and longest copy: {per_node(lambda n: f'''{num(n['txg']['base']['per_min'], 0)} and {num(txw(n)['per_min'], 0)}''')}; "
              f"median sync time: {per_node(lambda n: f'''{num(n['txg']['base']['sync_p50'], 0)} and {num(txw(n)['sync_p50'], 0)} ms''')}. " if all(n['txg']['base'] and txw(n) for _, _, n in NODES) else '')
           + ("<code>zpool status</code> showed no errors in any sample." if clean else "<code>zpool status</code> reported errors or a degraded state in at least one sample (section 7)."))
bul.append(f"<b>CPU:</b> share of all CPUs busy in the baseline hour: {per_node(lambda n: num(n['cpu_tbl']['busy']['base_mean'], 0), ' %')}; peak during the job: {per_node(lambda n: num(n['cpu_tbl']['busy']['job_max'], 0), ' %')}. "
           f"Peak system time: {per_node(lambda n: num(n['cpu_tbl']['system']['job_max'], 0), ' %')}. Busiest single CPU: {per_node(lambda n: num(n['cpu_tbl']['maxcore']['job_max'], 0), ' %')}.")
reclaim = {k: sum(n['vmstat'].get(k, {}).get('job_total', 0) for _, _, n in NODES) for k in ('pgscan_direct', 'pgscan_kswapd', 'allocstall_normal', 'allocstall_movable', 'pswpout', 'oom_kill')}
mempsi = max(max(n['psi'].get('memory_some', [0]) or [0]) for _, _, n in NODES)
bul.append(f"<b>Memory:</b> swing of MemAvailable across the job: {per_node(lambda n: num(n['mem_tbl']['MemAvailable']['job_max'] - n['mem_tbl']['MemAvailable']['job_min'], 1), ' GiB')}; ZFS ARC size: "
           f"{per_node(lambda n: f'''{num(n['mem_tbl']['ARC']['job_min'], 0)}–{num(n['mem_tbl']['ARC']['job_max'], 0)}''', ' GiB')}. "
           + ("No page reclaim, swap, OOM kill or memory pressure was recorded." if not any(reclaim.values()) and mempsi == 0 else
              "Reclaim activity during the job: " + E(', '.join(f'{k} {v:,.0f}' for k, v in reclaim.items() if v)) + (f"; memory pressure up to {num(mempsi, 1)} %." if mempsi else '.')))
if lat:
    w = lat[0]; base = N[w[2]]['disks'][w[3]]['sum']['base']['w_await']
    bul.append(f"<b>VM disks:</b> the slowest Longhorn device was {E(w[1])} on {LAB[w[2]]}: writes averaged {num(w[0], 0)} ms over its worst sampling interval, against {num(base, 1)} ms in the baseline hour.")
if locks:
    bul.append(f"<b>Replica locks:</b> the longest time a replica was locked for the file swap at the end of its purge was {num(LOCKMAX[0], 1)} s ({E(LOCKMAX[2])}, {LAB[LOCKMAX[3]]}). The engine-to-replica timeout is {TMO} s.")
if drives:
    media = sum(s['last'].get('Media and Data Integrity Errors', 0) for _, _, s in drives); crit = [f'{l} {d}' for l, d, s in drives if s['last'].get('Critical Warning', 0)]
    therm = [f'{l} {d}' for l, d, s in drives if s['last'].get('Thermal Temp. 1 Transition Count', 0) or s['last'].get('Thermal Temp. 2 Transition Count', 0) or s['last'].get('Warning Comp. Temperature Time', 0)]
    errl = [f"{l} {d} ({s['last']['Error Information Log Entries']})" for l, d, s in drives if s['last'].get('Error Information Log Entries', 0)]
    bul.append(f"<b>NVMe SMART:</b> {len(drives)} drives, {num(media, 0)} media errors" + (f", critical warning on {E(join_and(crit))}" if crit else ", no critical warning") + ". "
               + (f"Thermal-throttling or over-temperature history on {len(therm)} of them. " if therm else "No thermal-throttling history. ")
               + (f"Error-log entries: {E(join_and(errl))}." if errl else "No error-log entries."))
if HIST:
    bul.append(f"<b>Other nights in the logs:</b> {len(HIST)} nights ({day(dt.datetime.strptime(HIST[0]['date'], '%Y-%m-%d').replace(tzinfo=UTC).timestamp(), '%-d %b')} to "
               f"{day(dt.datetime.strptime(HIST[-1]['date'], '%Y-%m-%d').replace(tzinfo=UTC).timestamp(), '%-d %b')}), {len(hist_nights_tmo)} of them with replica R/W timeouts. "
               f"Since {nice_date(H['complete_from'])}, {H['lock_and_timeout'] + H['lock_no_timeout']} replica locks lasted {TMO} s or longer, and {H['lock_and_timeout']} of those had a timeout on the same volume that night.")
S.append(f'''<section id="summary"><p class="lead">{" ".join(lead)}</p>
<h3>What the capture shows</h3><ul>{"".join(f"<li>{x}</li>" for x in bul)}</ul>
{note("summary") or '<p class="note">Interpretation pending: the statements above are computed from the data. Add the analysis as notes (see the skill reference).</p>'}</section>''')

# ================================================================ 1 scope
S.append('<section id="scope"><h2>1. Scope and data</h2>')


def hw(n):
    h = n['hw']; parts = []
    if h.get('Model name'):
        parts.append(f"{h['Model name']}, {n['ncpu']} CPUs")
    parts.append(f"{num(n['mem_total_gib'], 0)} GiB RAM")
    models = {}
    for dev in n['nvme']:
        s = n['smart'].get(dev)
        if s and s.get('model'):
            models[s['model']] = models.get(s['model'], 0) + 1
    parts += [f"{c} × {m}" for m, c in models.items()]
    if n.get('pool'):
        parts.append(f"ZFS pool {n['pool']}")
    return E(', '.join(parts))


def runs(n):
    vms = sorted(q['name'] for q in n['qemu'].values())
    reps = n['procs']['job']['n'].get('Longhorn replica, all volumes', 0); engs = n['procs']['job']['n'].get('Longhorn engines, all volumes', 0)
    return E((f"VMs {', '.join(vms)}; " if vms else 'No VM; ') + f"{engs} Longhorn engines, {reps} replicas")


cov = lambda n: f"{dhm(n['overview']['from'])} to {dhm(n['overview']['to'])}"
S.append(tbl([''] + [lab for _, lab, _ in NODES], [
    ['Hardware'] + [hw(n) for _, _, n in NODES],
    ['Runs'] + [runs(n) for _, _, n in NODES],
    ['msu capture kept'] + [cov(n) for _, _, n in NODES],
    ['Samples'] + [f"{n['overview']['samples']:,} at {n['overview']['median_dt']:.0f} s; longest gap {n['overview']['max_gap_s']} s" for _, _, n in NODES],
]))
S.append(f'''<ul>
<li><b>Windows used below:</b> the job window is {hms(JOB0)}–{hms(JOB1)}, the baseline is {hms(B0)}–{hms(B1)} before it, and the charts show {hms(CH0)}–{hms(CH1)}.</li>
<li><b>Sampling:</b> CPU, memory, disk, ZFS kstat, cgroup and QEMU counters are read every interval. Process lists, per-process I/O, <code>zpool iostat</code>, transaction-group history and <code>smartctl</code> are read every third interval.</li>
</ul>''')
if all('t' in n['overview'] for _, _, n in NODES):
    o0 = min(n['overview']['from'] for _, _, n in NODES); o1 = max(n['overview']['to'] for _, _, n in NODES)
    ym = common_max(lambda n: max(n['overview']['nvme_w_mb_max']))
    ovp = ''.join(line_chart(f'{lab}: {n["overview"]["nvme"]} write throughput, highest interval of every 2 minutes', n['overview']['t'], [{'name': f'{n["overview"]["nvme"]} written', 'v': n['overview']['nvme_w_mb_max'], 'slot': 1}],
                             'MB/s', o0, o1, xticks=xticks_hours(o0, o1), tfmt='dhm', digits=0, ymax=ym, label_max={'series': 0, 'fmt': lambda v, t: f'{v:,.0f} MB/s at {hm(t)}'}) for _, lab, n in NODES)
    S.append(fig(f'{fno()} The job against the rest of the capture. Each point is the busiest sampling interval of a 2-minute bucket.', ovp))
S.append(note('scope') + '</section>')

# ================================================================ 2 job timeline
S.append('<section id="job"><h2>2. What ran: the snapshot and purge job</h2>')
S.append('''<p>For every volume the recurring job takes a snapshot and then deletes the oldest one. Deleting means a purge on every replica: the next-oldest snapshot's data is copied into
the deleted one (the log calls this "Coalescing"), then the replica takes its write lock, deletes the old file, hard-links the merged one in its place and reopens it (<code>Replica.ReplaceDisk</code> in the Longhorn engine).
The copy is where the I/O goes; the lock is when the replica answers nothing.</p>''')
order = sorted(job, key=lambda r: r.get('start') or min([d_.get('snap0', 9e18) for d_ in r['nodes'].values()] + [9e18]))
grows = []
for r in order:
    lanes = []
    for k in KEYS:
        d_ = r['nodes'].get(k, {}); segs = []
        if 'snap0' in d_ and 'snap1' in d_:
            segs.append((d_['snap0'], d_['snap1'], 3, f"{r['label']} | {LAB[k]} snapshot created | {hms(d_['snap0'])} | {d_['snap1'] - d_['snap0']:.2f} s"))
        if 'coal0' in d_ and 'coal1' in d_:
            segs.append((d_['coal0'], d_['coal1'], 1, f"{r['label']} | {LAB[k]} purge copy | {hms(d_['coal0'])} to {hms(d_['coal1'])} | {d_['coal1'] - d_['coal0']:.1f} s"))
        if 'lock0' in d_ and 'purge1' in d_:
            segs.append((d_['lock0'], d_['purge1'], 2, f"{r['label']} | {LAB[k]} replica locked for the file swap | {hms(d_['lock0'])} to {hms(d_['purge1'])} | {d_['purge1'] - d_['lock0']:.1f} s"))
        lanes.append({'name': SHORT[k], 'segs': segs})
    grows.append({'label': r['label'], 'lanes': lanes})
g0 = JOB0; g1 = JOB0 + max(20, -(-(JE - JOB0 + 4) // 10) * 10)
S.append(figw(f'{fno()} Job timeline per volume. One bar per node, in the order {E(join_and(SHORT[k] for k in KEYS))}.',
              gantt('Snapshot and purge steps per volume and node', grows, g0, g1),
              legend([(3, 'Snapshot created', 'rect'), (1, 'Purge copy ("Coalescing")', 'rect'), (2, 'Replica locked: old file deleted, new one linked', 'rect')])))
jhead = ['>#', 'Volume', 'Engine on', 'Job start', '>I/O held for snapshot, s'] + [f'>Snapshot on {SHORT[k]}, s' for k in KEYS] + ['>Copied per node, GB'] + [f'>Copy on {SHORT[k]}, s' for k in KEYS]
for k in KEYS:
    jhead += [f'>Replica locked on {SHORT[k]}, s', '>of which file delete']
jrows = []
for i, r in enumerate(order):
    gb = max((N[k]['copy_gb'].get(r['vol'], 0.0) for k in KEYS), default=0.0)
    row = [str(i + 1), E(r['label']), E(SHORT.get(r.get('engine_node'), r.get('engine_node') or '?')), hms(r['start']) if r.get('start') else '–', num(r.get('freeze_s'), 2)]
    row += [num(dur(r['nodes'].get(k, {}), 'snap0', 'snap1'), 2) for k in KEYS]
    row += [num(gb, 2) if gb >= 0.005 else '&lt;0.01'] + [num(dur(r['nodes'].get(k, {}), 'coal0', 'coal1'), 1) for k in KEYS]
    for k in KEYS:
        row += [num(dur(r['nodes'].get(k, {}), 'lock0', 'purge1'), 1), num(dur(r['nodes'].get(k, {}), 'lock0', 'link0'), 1)]
    jrows.append(row)
pj = NODES[0][2]['procs']['job']
S.append(tbl(jhead, jrows, 'dt small',
             foot=f'Times are from the Longhorn instance-manager logs. "Replica locked" runs from the log line <code>Removing old file</code> to <code>Done replacing disk</code>; "file delete" ends at <code>Hard linking</code>. '
                  f'Where a process flushed its log late the message\'s own 1 s timestamp is used, so these values are good to about 1 s. "Copied" is what each volume\'s <code>longhorn sync-agent</code> process wrote between {hms(pj["from"])} and {hms(pj["to"])} (per-process I/O counters).'))
jb = []
tot = copy_total(NODES[0][2])
if tot > 0:
    big = max(NODES[0][2]['copy_gb'].items(), key=lambda kv: kv[1])
    jb.append(f"<b>Size of the purge:</b> {per_node(lambda n: num(copy_total(n), 1), ' GB')} was read and written again, {num(100 * big[1] / tot, 0)} % of it for {E(vlabel(big[0]))}. The amount per volume is the data written to it between two earlier snapshots.")
if COPYMAX[0] > 0:
    r = next(r for r in job if r['vol'] == COPYMAX[3]); d_ = r['nodes'][COPYMAX[2]]
    after = [x['label'] for x in order if (x.get('start') or 0) > (r.get('start') or 9e18)]
    jb.append(f"<b>Longest copy:</b> {E(COPYMAX[1])}, {num(COPYMAX[0], 1)} s on {LAB[COPYMAX[2]]} ({hms(d_['coal0'])}–{hms(d_['coal1'])}). Snapshots are taken one volume at a time, but purges run on into the following volumes"
              + (f"; {len(after)} volume{'s' if len(after) != 1 else ''} came after it in the job order." if after else "."))
if locks and LOCKMAX[0] > 0:
    jb.append(f"<b>Replica locks:</b> the longest was {num(LOCKMAX[0], 1)} s for {E(LOCKMAX[2])} on {LAB[LOCKMAX[3]]}, of which {num(LOCKMAX[1], 1)} s was the delete of the old snapshot file. The engine drops a replica that does not answer for {TMO} s. "
              f"Locks of {num(TMO / 2, 0)} s or more that night: {E(join_and(f'{l[2]} on {SHORT[l[3]]} ({l[0]:.1f} s)' for l in locks if l[0] >= TMO / 2) or 'none')}.")
slow_snap = [(dur(r['nodes'].get(k, {}), 'snap0', 'snap1') or 0, r['label'], k) for r in job for k in KEYS]
slow_snap = [x for x in slow_snap if x[0] >= 2]
waits = [((r['lock0'] - r['start']), r['label']) for r in job if r.get('start') and r.get('lock0') and r['lock0'] - r['start'] >= 5]
held = [(r['freeze_s'], r['label']) for r in job if (r.get('freeze_s') or 0) >= 2]
if slow_snap or waits or held:
    parts = []
    if held: parts.append('guest I/O held for the snapshot: ' + join_and(f'{l} {s:.1f} s' for s, l in sorted(held, reverse=True)))
    if slow_snap: parts.append('snapshot file creation of 2 s or more: ' + join_and(f'{l} on {SHORT[k]} {s:.1f} s' for s, l, k in sorted(slow_snap, reverse=True)))
    if waits: parts.append('engine waited 5 s or more between starting the snapshot and its first replica call: ' + join_and(f'{l} {s:.1f} s' for s, l in sorted(waits, reverse=True)))
    jb.append('<b>Other stalls:</b> ' + E('; '.join(parts)) + '.')
jb.append("<b>Timeouts:</b> " + ("neither engine log has an <code>R/W Timeout</code> line in the job hour." if not timeouts else
                                  E(join_and(f"{t['label']} at {hms(t['t'])}" for t in timeouts)) + '.'))
if events_known:
    jb.append("<b>VM pauses:</b> " + ("the kube events hold no I/O-error pause for this night." if not pauses else E(join_and(f"{p['object']} at {hms(p['t'])}" for p in pauses)) + '.'))
S.append('<ul>' + ''.join(f'<li>{x}</li>' for x in jb) + '</ul>' + note('job') + '</section>')

# ================================================================ 3 history
S.append('<section id="history"><h2>3. How this night compares with the others in the logs</h2>')
hv, hvl = H['volume'], H['volume_label']
if HIST and hv:
    wk = lambda d_: d_.weekday() == dt.datetime.strptime(D['night'], '%Y-%m-%d').weekday()
    cats, lcats = [], []
    for r in HIST:
        v = r['copy_s'].get(hv, 0.0); d_ = dt.datetime.strptime(r['date'], '%Y-%m-%d')
        nto = len([x for x in r['timeouts'] if x != '?']); tl = ', '.join(vlabel(x) for x in r['timeouts']) or 'none'
        mark = 'multi' if nto >= 2 else ('one' if nto == 1 else None)
        tick = d_.strftime('%-d %b') if wk(d_) else None; tick2 = d_.strftime('%a') if wk(d_) else None
        cats.append({'v': v, 'tick': tick, 'tick2': tick2, 'cap': None, 'mark': mark,
                     'tip': f"{d_.strftime('%a %-d %b')} | {hvl} purge copy: {v:,.0f} s | all volumes: {r['total_copy_s']:,.0f} s | replica timeouts: {tl}"})
        ml_ = r['max_lock']
        lcats.append({'v': ml_['s'], 'tick': tick, 'tick2': tick2, 'cap': None, 'mark': mark,
                      'tip': f"{d_.strftime('%a %-d %b')} | longest replica lock: {ml_['s']:.1f} s ({vlabel(ml_['vol'])}, {LAB.get(ml_['node'], ml_['node'])}) | replica timeouts: {tl}"})
    # label the few tallest bars only
    for cs, fmt_ in ((cats, lambda v: f'{v:,.0f} s'), (lcats, lambda v: f'{v:.0f} s')):
        med = sorted(c['v'] for c in cs)[len(cs) // 2]
        for c in sorted(cs, key=lambda c: -c['v'])[:6]:
            if c['v'] > max(3 * med, 1):
                c['cap'] = fmt_(c['v'])
    mleg = '<span class="li"><span class="mk-multi"></span>Replica timeouts on two or more volumes that night</span><span class="li"><span class="mk-one"></span>Timeout on one volume</span>'
    S.append(figw(f'{fno()} Duration of the purge copy for {E(hvl)}, the volume with the longest copy in the logs, per night (longest of the nodes).',
                  columns('Seconds spent copying, per night', cats, 's'), f'<div class="legend"><span class="li"><span class="key rect s1"></span>Purge copy duration</span>{mleg}</div>'))
    S.append(figw(f'{fno()} Longest time any replica was locked for the file swap, per night. The engine drops a replica that does not answer for {TMO} s.',
                  columns('Longest replica lock per night, seconds (any node)', lcats, 's', thresh=(TMO, None), ymax=max(5 * TMO, min(max(c['v'] for c in lcats), 10 * TMO))),
                  f'<div class="legend"><span class="li"><span class="key rect s1"></span>Longest replica lock</span><span class="li"><span class="key line thresh"></span>Engine-to-replica timeout, {TMO} s</span>{mleg}</div>',
                  'Logs start on ' + E(join_and(f"{nice_date(d)} for {LAB.get(n, n)}" for n, d in H['node_first_night'].items())) + '. A lock is only measured when the replica logs the end of the step, so a replica that was dropped mid-step is missing here.'))
    hrows = []
    for r in HIST[-35:]:
        d_ = dt.datetime.strptime(r['date'], '%Y-%m-%d')
        over = sorted(((m.get('lock_s', 0), vlabel(v), n_) for n_, vs in r['nodes'].items() for v, m in vs.items() if m.get('lock_s', 0) >= TMO * 0.75), reverse=True)
        hrows.append([f"<span class=nw>{d_.strftime('%a %-d %b')}</span>", num(r['copy_s'].get(hv, 0), 0), num(r['total_copy_s'], 0),
                      E('; '.join(f'{v} on {SHORT.get(n_, n_)}: {s_:.1f} s' for s_, v, n_ in over[:4]) or '–'), E(', '.join(vlabel(x) for x in r['timeouts']) or '–')])
    S.append(tbl(['Night', f'>{hvl} copy, s', '>Copy, all volumes, s', f'Replica locks of {num(TMO * 0.75, 0)} s or longer', 'Volumes with a replica R/W timeout'], hrows, 'dt small', caption='Per night (most recent 35)'))
    wd = H['by_weekday']
    S.append(tbl(['Weekday of the job'] + ['>' + d for d in ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun') if d in wd],
                 [['Nights'] + [str(wd[d]['n']) for d in ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun') if d in wd],
                  ['Median copy, s'] + [num(wd[d]['median'], 0) for d in ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun') if d in wd],
                  ['Longest copy, s'] + [num(wd[d]['max'], 0) for d in ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun') if d in wd]], 'dt half', caption=f'{E(hvl)}: purge copy by weekday'))
    if D['calibration']:
        crow = [[c['night'], c['written_on'] or '–', num(c['size_gb'], 2)] + [num(c['copy_s'].get(k), 1) for k in KEYS] + [num(c['rate_gb_s'], 2), E(c['source'])] for c in D['calibration']]
        S.append(tbl(['Night', 'Data written on', '>Amount, GB'] + [f'>Copy on {SHORT[k]}, s' for k in KEYS] + ['>Rate, GB/s', 'Amount from'], crow, 'dt', caption=f'{E(hvl)}: copy rate on the nights where the amount of data is known'))
    hb = []
    if D.get('retain'):
        r_ = D['retain']
        hb.append(f"<b>Which data a purge copies:</b> with {r_} snapshots retained, the job on day N merges what the VM wrote between the snapshots of day N−{r_} and day N−{r_ - 1}.")
    hb.append(f"<b>Lock time against timeouts:</b> since {nice_date(H['complete_from'])} (the first night all nodes' logs cover) a replica was locked for {TMO} s or longer {H['lock_and_timeout'] + H['lock_no_timeout']} times, "
              f"and {H['lock_and_timeout']} of those had an R/W timeout on that volume the same night. {H['timeout_no_lock']} timeouts have no lock of that length in the logs.")
    S.append('<ul>' + ''.join(f'<li>{x}</li>' for x in hb) + '</ul>')
else:
    S.append('<p>The instance-manager logs hold no purge history.</p>')
S.append(note('history') + '</section>')

# ================================================================ 4 CPU
S.append('<section id="cpu"><h2>4. CPU</h2>')
ym = common_max(lambda n: max(a + b_ + c + d_ for a, b_, c, d_ in zip(n['cpu']['user'], n['cpu']['system'], n['cpu']['irq'], n['cpu']['iowait'])))
cpl = ''.join(line_chart(f'{lab}: CPU time, % of {n["ncpu"]} CPUs', n['t'], [{'name': 'User (incl. VM guests)', 'v': n['cpu']['user'], 'slot': 1}, {'name': 'System (kernel)', 'v': n['cpu']['system'], 'slot': 2},
                                                                              {'name': 'IRQ + softirq', 'v': n['cpu']['irq'], 'slot': 3}, {'name': 'I/O wait', 'v': n['cpu']['iowait'], 'slot': 4}],
                         '% of all CPUs', CH0, CH1, band=BAND, stacked=True, ymax=ym, digits=1) for _, lab, n in NODES)
S.append(fig(f'{fno()} CPU time by class per sampling interval. I/O wait is idle time with I/O pending and is stacked on top of the busy classes.', cpl,
             legend([(1, 'User (incl. VM guests)', 'rect'), (2, 'System (kernel)', 'rect'), (3, 'IRQ + softirq', 'rect'), (4, 'I/O wait', 'rect')])))
hml = ''.join(heatmap(f'{lab}: busy % per CPU (rows are CPU 0 to {n["ncpu"] - 1})', n['t'], n['percore'], 60.0, BAND) for _, lab, n in NODES)
S.append(fig(f'{fno()} Per-CPU utilisation (user + system + IRQ) per sampling interval. The line under each plot marks the job.', hml, scale_legend(60)))
spec = [('busy', 'Busy, % of all CPUs', 1), ('user', 'User, %', 1), ('system', 'System, %', 1), ('irq', 'IRQ + softirq, %', 2), ('iowait', 'I/O wait, %', 1),
        ('maxcore', 'Busiest single CPU, % busy', 0), ('cores90', 'CPUs above 90 % busy', 0), ('maxcore_iow', 'Highest I/O wait on one CPU, %', 0),
        ('running', 'Runnable tasks (sampled)', 0), ('blocked', 'Tasks blocked on I/O (sampled)', 0), ('load1', 'Load average, 1 min', 1), ('ctxt', 'Context switches per second', 0),
        ('psi_cpu_some', 'CPU pressure "some", % of time', 2), ('psi_io_some', 'I/O pressure "some", % of time', 1), ('psi_io_full', 'I/O pressure "full", % of time', 1)]
head = ['Metric (per sampling interval)']
for _, lab, _n in NODES:
    head += [f'>{lab} baseline mean', '>baseline max', '>job mean', '>job max']
crow = []
for k, lab_, d_ in spec:
    if not all(k in n['cpu_tbl'] for _, _, n in NODES): continue
    row = [lab_]
    for _, _, n in NODES:
        a = n['cpu_tbl'][k]; row += [num(a['base_mean'], d_), num(a['base_max'], d_), num(a['job_mean'], d_), num(a['job_max'], d_)]
    crow.append(row)
S.append(tbl(head, crow, 'dt'))
cb = [f"<b>Shape:</b> system (kernel) time went from {per_node(lambda n: num(n['cpu_tbl']['system']['base_mean'], 1), ' %')} in the baseline hour to a peak of {per_node(lambda n: num(n['cpu_tbl']['system']['job_max'], 0), ' %')}; "
      f"user time peaked at {per_node(lambda n: num(n['cpu_tbl']['user']['job_max'], 0), ' %')}.",
      f"<b>Per CPU:</b> the busiest single CPU reached {per_node(lambda n: num(n['cpu_tbl']['maxcore']['job_max'], 0), ' %')}; at most {per_node(lambda n: num(n['cpu_tbl']['cores90']['job_max'], 0))} CPUs were above 90 % in one interval.",
      f"<b>I/O wait:</b> up to {per_node(lambda n: num(n['cpu_tbl']['iowait']['job_max'], 0), ' %')} of all CPU time, and up to {per_node(lambda n: num(n['cpu_tbl']['maxcore_iow']['job_max'], 0), ' %')} on a single CPU."]
if all('psi_io_full' in n['cpu_tbl'] for _, _, n in NODES):
    cb.append(f"<b>Pressure:</b> CPU pressure peaked at {per_node(lambda n: num(n['cpu_tbl']['psi_cpu_some']['job_max'], 1), ' %')}. I/O pressure \"full\" (every runnable task stalled on I/O) reached {per_node(lambda n: num(n['cpu_tbl']['psi_io_full']['job_max'], 0), ' %')}.")
S.append('<ul>' + ''.join(f'<li>{x}</li>' for x in cb) + '</ul>')
for key, lab, n in NODES:
    pj, pb = n['procs']['job'], n['procs']['base']
    agents = sum(v for g, v in pj['cpu'].items() if g.startswith('Longhorn sync-agent'))
    rows = [['Longhorn sync-agents (purge copy), all volumes', str(sum(c for g, c in pj['n'].items() if g.startswith('Longhorn sync-agent'))), num(agents, 2), num(sum(v for g, v in pb['cpu'].items() if g.startswith('Longhorn sync-agent')), 2)]]
    for g, v in pj['cpu'].items():
        if g.startswith('Longhorn sync-agent') or v < 0.07: continue
        rows.append([E(g), str(pj['n'].get(g, '')), num(v, 2), num(pb['cpu'].get(g, 0), 2)])
    rows.sort(key=lambda r: -float(r[2].replace(',', '')))
    rows.append(['<b>All processes seen</b>', '', f"<b>{num(sum(pj['cpu'].values()), 1)}</b>", f"<b>{num(sum(pb['cpu'].values()), 1)}</b>"])
    S.append(tbl(['Process group', '>Processes', f'>CPUs used, {hms(pj["from"])}–{hms(pj["to"])}', '>CPUs used, baseline hour'], rows, 'dt half', caption=f'{lab}: CPU by process group'))
S.append('<p class="note">From <code>ps</code> every third interval. Its TIME column has 1 s resolution per process, so groups of many small threads are undercounted: the tables account for '
         + per_node(lambda n: f"{num(sum(n['procs']['job']['cpu'].values()), 1)} of the {num(busy_cpus(n), 1)} CPUs that <code>/proc/stat</code> shows busy") + ' over the same period.</p>')
vrows = []
for key, lab, n in NODES:
    for pid, q in sorted(n['qemu'].items(), key=lambda kv: -kv[1]['base']['cores']):
        vrows.append([E(q['name']), lab, str(q.get('vcpus', '')), num(q['rss_gb'], 1), num(q['base']['cores'], 2), num(q['job']['cores'], 2), num(q['base']['guest'], 2), num(q['job']['guest'], 2),
                      num(q['base']['runq_wait_ms_s'], 2), num(q['job']['runq_wait_ms_s'], 2)])
if vrows:
    S.append(tbl(['VM (QEMU process)', 'Node', '>vCPUs', '>RSS, GiB', '>CPUs used, baseline', '>job', '>of which guest, baseline', '>job', '>Main thread run-queue wait, ms/s, baseline', '>job'], vrows, 'dt',
                 caption='VMs: CPU from /proc/&lt;pid&gt;/stat every interval'))
thr = [[E(t['pod']), lab, num(t['base_n'], 0) + ' of ' + num(t['base_periods'], 0), num(t['base_s'], 1), num(t['job_n'], 0) + ' of ' + num(t['job_periods'], 0), num(t['job_s'], 2)] for _, lab, n in NODES for t in n['cg_cpu']['throttled']]
S.append(tbl(['Pod', 'Node', '>Throttled periods, baseline hour', '>Throttled time, s', '>Throttled periods, job', '>Throttled time, s'], thr or [['none', '', '', '', '', '']], 'dt',
             caption='cgroup CPU throttling (cpu.stat), pods with any throttled period'))
S.append(f'''<ul>
<li><b>cgroups:</b> the capture has <code>cpu.stat</code> for {per_node(lambda n: str(n['cg_cpu']['n_cgroups']), ' cgroups')}; {per_node(lambda n: str(n['cg_cpu']['with_quota']), ' pods')} have a CPU quota.</li>
<li><b>Not in the capture:</b> on a cgroup v1 host <code>cpu.stat</code> holds only throttling counters. Per-cgroup CPU usage (<code>cpuacct.usage</code>) is not collected, so usage is attributed by process instead.</li>
</ul>''')
S.append(note('cpu') + '</section>')

# ================================================================ 5 memory
S.append('<section id="mem"><h2>5. Memory</h2>')
ym = common_max(lambda n: max(n['mem']['MemAvailable'] + n['mem']['ARC']))
mml = ''.join(line_chart(f'{lab}: memory, GiB of {num(n["mem_total_gib"], 0)}', n['mem_t'], [{'name': 'MemAvailable', 'v': n['mem']['MemAvailable'], 'slot': 1}, {'name': 'ZFS ARC', 'v': n['mem']['ARC'], 'slot': 2},
                                                                                           {'name': 'Slab', 'v': n['mem']['Slab'], 'slot': 3}], 'GiB', CH0, CH1, band=BAND, ymax=ym, digits=1) for _, lab, n in NODES)
S.append(fig(f'{fno()} Memory around the job.', mml, legend([(1, 'MemAvailable', 'line'), (2, 'ZFS ARC size', 'line'), (3, 'Kernel slab', 'line')])))
mrows = []
for k, lab_, d_ in (('MemAvailable', 'MemAvailable, GiB', 1), ('MemFree', 'MemFree, GiB', 1), ('AnonPages', 'Anonymous pages (mostly VM RAM), GiB', 1), ('Cached', 'Page cache, GiB', 2), ('Slab', 'Kernel slab, GiB', 2),
                  ('ARC', 'ZFS ARC size, GiB', 2), ('Dirty', 'Dirty page cache, MiB', 1), ('Writeback', 'Writeback, MiB', 1)):
    row = [lab_]
    for _, _, n in NODES:
        a = n['mem_tbl'][k]; row += [f"{num(a['base_min'], d_)} – {num(a['base_max'], d_)}", f"{num(a['job_min'], d_)} – {num(a['job_max'], d_)}"]
    mrows.append(row)
head = ['Metric (range of samples)']
for _, lab, _n in NODES:
    head += [f'>{lab} baseline', f'>{lab} job']
S.append(tbl(head, mrows, 'dt'))
vk = [k for k in ('pgscan_kswapd', 'pgscan_direct', 'pgsteal_kswapd', 'pgsteal_direct', 'allocstall_normal', 'allocstall_movable', 'pswpin', 'pswpout', 'oom_kill', 'pgmajfault') if all(k in n['vmstat'] for _, _, n in NODES)]
head = ['Reclaim counter (/proc/vmstat), events']
for _, lab, _n in NODES:
    head += [f'>{lab} baseline hour', f'>{lab} job']
S.append(tbl(head, [[k] + [x for _, _, n in NODES for x in (num(n['vmstat'][k]['base_total'], 0), num(n['vmstat'][k]['job_total'], 0))] for k in vk], 'dt half'))
cgrows = []
for key, lab, n in NODES:
    for r in [x for x in n['cg_mem'] if x['pod'] or x['name'] in ('(root: whole node)', 'eve')][:7]:
        cgrows.append([E(r['name']), lab, num(r['rss_gib'], 2), num(r['rss_range_mib'], 1), num(r['cache_gib'], 2), num(r['cache_range_mib'], 1), num(r['dirty_max_mib'], 1), num(r['majfault_job'], 0)])
S.append(tbl(['cgroup', 'Node', '>RSS, GiB', '>RSS swing in job, MiB', '>Page cache, GiB', '>Cache swing in job, MiB', '>Max dirty, MiB', '>Major faults in job'], cgrows, 'dt',
             caption='cgroup memory (memory.stat), largest cgroups'))
S.append(f'''<ul>
<li><b>MemAvailable:</b> moved by {per_node(lambda n: num(n['mem_tbl']['MemAvailable']['job_max'] - n['mem_tbl']['MemAvailable']['job_min'], 1), ' GiB')} during the job; its range in the baseline hour was {per_node(lambda n: num(n['mem_tbl']['MemAvailable']['base_max'] - n['mem_tbl']['MemAvailable']['base_min'], 1), ' GiB')}.</li>
<li><b>ZFS ARC:</b> {per_node(lambda n: f"{num(n['mem_tbl']['ARC']['job_min'], 1)}–{num(n['mem_tbl']['ARC']['job_max'], 1)} GiB against a limit of {num(n['arc']['c_max_gib'], 1)}")}; ARC memory throttling triggered {per_node(lambda n: num(n['arc']['memory_throttle_job'], 0))} times.</li>
<li><b>Page cache:</b> dirty data peaked at {per_node(lambda n: num(n['mem_tbl']['Dirty']['job_max'], 0), ' MiB')}. The purge copy uses direct I/O, so it does not pass through the page cache.</li>
<li><b>cgroups:</b> <code>memory.stat</code> is captured for {per_node(lambda n: str(n['cg_mem_n']), ' cgroups')}; the table lists the largest and how far each moved during the job.</li>
</ul>''')
S.append(note('mem') + '</section>')

# ================================================================ 6 disk
S.append('<section id="disk"><h2>6. Disk I/O</h2>')
ym = common_max(lambda n: max(n['disks'][nv0(n)]['w_mb'] + n['disks'][nv0(n)]['r_mb'] + n['disks'][n['zvol']]['w_mb'] + n['disks'][n['zvol']]['r_mb']))
dl = ''.join(line_chart(f'{lab}: {nv0(n)} throughput', n['disks'][nv0(n)]['t'], [{'name': 'Written', 'v': n['disks'][nv0(n)]['w_mb'], 'slot': 1}, {'name': 'Read', 'v': n['disks'][nv0(n)]['r_mb'], 'slot': 2}],
                        'MB/s', CH0, CH1, band=BAND, ymax=ym, digits=0) for _, lab, n in NODES)
S.append(fig(f'{fno()} Throughput of the first NVMe drive of each node. The other pool members are in the table below.', dl, legend([(1, 'Written', 'line'), (2, 'Read', 'line')])))
zl = ''.join(line_chart(f'{lab}: {n["zvol"]} (Longhorn zvol) throughput', n['disks'][n['zvol']]['t'], [{'name': 'Written', 'v': n['disks'][n['zvol']]['w_mb'], 'slot': 1}, {'name': 'Read', 'v': n['disks'][n['zvol']]['r_mb'], 'slot': 2}],
                        'MB/s', CH0, CH1, band=BAND, ymax=ym, digits=0) for _, lab, n in NODES)
S.append(fig(f'{fno()} Throughput of the zvol that holds the Longhorn replica files. Where the purge reads and rewrites the same data the two lines coincide.', zl, legend([(1, 'Written', 'line'), (2, 'Read', 'line')])))
ul = ''.join(line_chart(f'{lab}: device utilisation', n['disks'][n['zvol']]['t'], [{'name': f'{n["zvol"]} (Longhorn zvol)', 'v': n['disks'][n['zvol']]['util'], 'slot': 1}, {'name': nv0(n), 'v': n['disks'][nv0(n)]['util'], 'slot': 2}],
                        '% of time busy', CH0, CH1, band=BAND, ymax=100, digits=0) for _, lab, n in NODES)
S.append(fig(f'{fno()} Share of each interval in which the device had I/O in flight.', ul, legend([(1, 'Longhorn zvol', 'line'), (2, 'First NVMe drive', 'line')])))
drows = []
for key, lab, n in NODES:
    lh = set(n['devmap'])
    devs = n['nvme'] + sorted(d_ for d_ in n['disks'] if d_.startswith('zd')) + sorted(d_ for d_ in n['disks'] if d_.startswith(('sd', 'dm-')) and d_ not in lh)
    for dev in devs:
        s = n['disks'].get(dev, {}).get('sum')
        if not s: continue
        role = 'NVMe' if dev.startswith('nvme') else (f"zvol {n['pool']}/{n['zvol_names'][dev]}" if dev in n['zvol_names'] else ('zvol' if dev.startswith('zd') else 'other disk'))
        b_, j = s['base'], s['job']; f0 = lambda v: num(v, 0 if v > 10 else 1)
        drows.append([dev, lab, E(role), num(b_['w_mb'], 1), f0(j['w_mb']), f0(j['w_mb_max']), num(b_['r_mb'], 1), f0(j['r_mb']), f0(j['r_mb_max']),
                      num(j['w_iops_max'], 0), num(j['r_iops_max'], 0), num(b_['w_await'], 2), num(j['w_await'], 2), num(j['w_await_max'], 2), num(b_['r_await'], 2), num(j['r_await'], 2),
                      num(b_['util'], 1), num(j['util'], 0), num(j['util_max'], 0), num(j['aqu'], 2), num(j['w_gb'], 1), num(j['r_gb'], 1)])
S.append(tbl(['Device', 'Node', 'Role', '>Written MB/s, baseline', '>job mean', '>job peak', '>Read MB/s, baseline', '>job mean', '>job peak', '>Peak writes/s', '>Peak reads/s',
              '>Write latency ms, baseline', '>job mean', '>worst interval', '>Read latency ms, baseline', '>job mean', '>Utilisation %, baseline', '>job mean', '>job peak', '>Mean queue depth, job', '>Written in job, GB', '>Read in job, GB'], drows, 'dt small',
             caption='Host block devices (/proc/diskstats). Latency is time per completed request, including queueing.'))
S.append(f'''<ul>
<li><b>Volume:</b> {per_node(lambda n: f"{num(zdsum(n, 'job')['w_gb'], 0)} GB written to and {num(zdsum(n, 'job')['r_gb'], 0)} GB read from the Longhorn zvol")}. Each NVMe drive took {per_node(lambda n: num(nvsum(n, 'job')['w_gb'], 0), ' GB')} of writes; {per_node(lambda n: num(n['zfs']['job']['zil_gb'], 0), ' GB')} went through the ZFS intent log.</li>
<li><b>NVMe drives:</b> write latency {per_node(lambda n: f"{num(nvsum(n, 'base')['w_await'], 2)} ms before, {num(nvsum(n, 'job')['w_await'], 2)} ms during")}; busiest interval {per_node(lambda n: num(nvsum(n, 'job')['util_max'], 0), ' %')} utilised.</li>
<li><b>Longhorn zvol:</b> busiest interval {per_node(lambda n: num(zdsum(n, 'job')['util_max'], 0), ' %')} utilised, with a mean request time of {per_node(lambda n: num(zdsum(n, 'job')['w_await'], 2), ' ms')} for writes.</li>
</ul>''')
allitems = []
for key, lab, n in NODES:
    items, rows = [], []
    for dev, info in sorted(n['devmap'].items(), key=lambda kv: -(n['disks'].get(kv[0], {}).get('sum', {}).get('job', {}).get('w_await_max', 0))):
        dd = n['disks'].get(dev)
        if not dd: continue
        b_, j = dd['sum']['base'], dd['sum']['job']; nowr = j['w_iops'] < 0.05; vol = info['label']
        items.append((vol, 0 if nowr else j['w_await_max'], '(no writes during the job)' if nowr else f"(baseline {num(b_['w_await'], 1)})",
                      f"{vol} ({dev}) | " + ('no writes during the job' if nowr else f"worst interval: write latency {num(j['w_await_max'], 0)} ms, ending {hms(j['w_await_max_t'])}") + f" | baseline mean {num(b_['w_await'], 2)} ms"))
        rows.append([E(vol), dev, num(b_['w_await'], 2), '–' if nowr else num(j['w_await'], 1), '–' if nowr else num(j['w_await_max'], 0), '–' if nowr else hms(j['w_await_max_t']), num(b_['r_await'], 2), num(j['r_await'], 1),
                     num(j['r_await_max'], 0), hms(j['r_await_max_t']), num(j['inflight_max'], 0), num(j['w_iops'], 1), num(j['r_iops'], 1)])
    n['_lat_items'], n['_lat_rows'] = items, rows
    allitems += items
if allitems:
    vmax = max(x[1] for x in allitems) or 1
    S.append(fig(f'{fno()} Worst interval of write latency on each Longhorn iSCSI device during the job. These are the disks the VMs see.',
                 ''.join(hbars(f'{lab}: mean write latency in the worst interval', n['_lat_items'], 'ms', vmax=vmax, fmt=lambda v: num(v, 0)) for _, lab, n in NODES if n['_lat_items'])))
    for key, lab, n in NODES:
        if n['_lat_rows']:
            S.append(tbl(['Volume', 'Device', '>Write latency ms, baseline', '>job mean', '>worst interval', 'ending', '>Read latency ms, baseline', '>job mean', '>worst interval', 'ending', '>Max in flight', '>Writes/s in job', '>Reads/s in job'],
                         n['_lat_rows'], 'dt small', caption=f'{lab}: Longhorn devices (what the VMs on this node see)'))
if all('io_some' in n['psi'] for _, _, n in NODES):
    ym = common_max(lambda n: max(n['psi']['io_some'] + n['psi']['io_full']), 5)
    pl = ''.join(line_chart(f'{lab}: I/O pressure', n['t'], [{'name': 'Some tasks stalled', 'v': n['psi']['io_some'], 'slot': 1}, {'name': 'All runnable tasks stalled ("full")', 'v': n['psi']['io_full'], 'slot': 2}],
                            '% of time', CH0, CH1, band=BAND, ymax=ym, digits=1) for _, lab, n in NODES)
    S.append(fig(f'{fno()} Pressure stall information for I/O (/proc/pressure/io), share of each interval.', pl, legend([(1, 'Some tasks stalled on I/O', 'line'), (2, 'All runnable tasks stalled ("full")', 'line')])))
groups = sorted({g for _, _, n in NODES for g in n['procs']['job']['write_gb']}, key=lambda g: -max(n['procs']['job']['read_gb'].get(g, 0) + n['procs']['job']['write_gb'].get(g, 0) for _, _, n in NODES))
prow = []
for g in groups:
    vals = [x for _, _, n in NODES for x in (n['procs']['job']['read_gb'].get(g, 0), n['procs']['job']['write_gb'].get(g, 0))]
    if max(vals) >= 0.05:
        prow.append([E(g)] + [num(v, 2) for v in vals])
head = ['Process group']
for _, lab, _n in NODES:
    head += [f'>{lab} read, GB', '>written, GB']
S.append(tbl(head, prow, 'dt half', caption=f'Bytes read from and written to storage per process group across the job ({hms(pj["from"])}–{hms(pj["to"])}, /proc/&lt;pid&gt;/io)',
             foot='The figure of a shell or supervisor process includes the commands it has run and reaped. The zvol task queue threads show the copy a second time, at the layer below the sync-agents.'))
if lat:
    w = lat[0]; n = N[w[2]]; j = n['disks'][w[3]]['sum']['job']
    over = [(l[0], LAB[l[3]]) for l in locks if l[4] == w[4] and l[0] >= 1]
    r = next((r for r in job if r['vol'] == w[4]), None)
    inside = []
    if r:
        for k in KEYS:
            d_ = r['nodes'].get(k, {})
            if 'lock0' in d_ and 'purge1' in d_ and d_['lock0'] < j['w_await_max_t'] and d_['purge1'] > j['w_await_max_t'] - 12:
                inside.append(f"{d_['purge1'] - d_['lock0']:.1f} s on {LAB[k]}")
    S.append(f'''<ul><li><b>Slowest device:</b> {E(w[1])} on {LAB[w[2]]} had up to {num(j['inflight_max'], 0)} requests in flight and a mean write time of {num(w[0], 0)} ms in its worst interval (ending {hms(j['w_await_max_t'])}), while the zvol underneath answered in {num(zdsum(n, 'job')['w_await'], 2)} ms.'''
             + (f" That interval overlaps a replica lock of this volume: {E(join_and(inside))}." if inside else " No replica lock of this volume overlaps that interval.") + '</li></ul>')
S.append(note('disk') + '</section>')

# ================================================================ 7 ZFS
S.append('<section id="zfs"><h2>7. ZFS: pool I/O, latency and queues</h2>')
ym = common_max(lambda n: max(n['txg']['sync_ms'] or [1]))
tl = ''.join(line_chart(f'{lab}: time to sync each transaction group', n['txg']['t'], [{'name': 'Sync time', 'v': n['txg']['sync_ms'], 'slot': 1}], 'ms', CH0, CH1, band=BAND, ymax=ym, digits=0, markers=True) for _, lab, n in NODES)
S.append(fig(f'{fno()} Sync time of every ZFS transaction group, plotted at the time the group was opened.', tl))
ym = common_max(lambda n: max(n['txg']['written_mb'] or [1]))
wl = ''.join(line_chart(f'{lab}: bytes written per transaction group', n['txg']['t'], [{'name': 'Written (all mirror sides)', 'v': n['txg']['written_mb'], 'slot': 1}], 'MB', CH0, CH1, band=BAND, ymax=ym, digits=0, markers=True) for _, lab, n in NODES)
S.append(fig(f'{fno()} Data written by each transaction group. Points bunch together where groups close faster than the usual 5 s.', wl))
trow = []
for k, lab_, d_ in (('per_min', 'Transaction groups per minute', 1), ('open_p50', 'Time a group stays open, median, s', 2), ('dirty_p50', 'Dirty data per group, median, MB', 0), ('dirty_max', 'Dirty data per group, max, MB', 0),
                  ('written_p50', 'Written per group, median, MB', 0), ('written_max', 'Written per group, max, MB', 0), ('sync_p50', 'Sync time, median, ms', 0), ('sync_p95', 'Sync time, 95th percentile, ms', 0), ('sync_max', 'Sync time, max, ms', 0),
                  ('written_sum_gb', 'Total written by all groups, GB', 1)):
    trow.append([lab_] + [num((n['txg'][w] or {}).get(k), d_) for _, _, n in NODES for w in ('base', 'job', 'peak')])
head = ['Transaction groups (kstat txgs)']
for _, lab, _n in NODES:
    head += [f'>{lab} baseline hour', '>job', '>during the longest copy']
S.append(tbl(head, trow, 'dt', foot='"During the longest copy" is ' + E(join_and(f"{hms(n['txg']['peak_window'][0])}–{hms(n['txg']['peak_window'][1])} on {lab} ({vlabel(n['txg']['peak_vol'])})" for _, lab, n in NODES if n['txg']['peak_window'])) + '.'))
ms = lambda v: '–' if v is None else (f'{v * 1000:,.0f} µs' if v < 1 else f'{v:,.0f} ms')
hrow = []
for key, lab, n in NODES:
    for col, cl in (('total_w', 'Write, total (queue + device)'), ('disk_w', 'Write, device only'), ('syncq_w', 'Write, sync queue wait'), ('asyncq_w', 'Write, async queue wait'), ('total_r', 'Read, total'), ('disk_r', 'Read, device only')):
        for w, wl_ in (('base', 'baseline hour'), ('job', 'job')):
            h = n['zhist'][w][col]
            hrow.append([lab, cl, wl_, num(h['n'], 0), ms(h['p50']), ms(h['p99']), ms(h['p999']), ms(h['max']), num(h['ge16ms'], 0), num(h['ge134ms'], 0), num(h['ge1s'], 0)])
S.append(tbl(['Node', 'Latency class', 'Window', '>I/Os', '>Median', '>99th pct', '>99.9th pct', '>Slowest bucket', '>I/Os ≥ 16 ms', '>I/Os ≥ 134 ms', '>I/Os ≥ 1 s'], hrow, 'dt small',
             caption='Pool latency histograms (<code>zpool iostat -w</code>), difference between the samples that bracket each window. Values are the upper bound of the histogram bucket; every I/O is counted.'))
qrow = []
for key, lab, n in NODES:
    for s in n['zqueue']['samples']:
        qrow.append([lab, hms(s['t']), f"{s['syncq_r_pend']} / {s['syncq_r_activ']}", f"{s['syncq_w_pend']} / {s['syncq_w_activ']}", f"{s['asyncq_r_pend']} / {s['asyncq_r_activ']}", f"{s['asyncq_w_pend']} / {s['asyncq_w_activ']}"])
    bm = n['zqueue']['base_max']
    qrow.append([lab, f"baseline hour, max of {n['zqueue']['n_base']} samples", f"{bm.get('syncq_r_pend', 0)} / {bm.get('syncq_r_activ', 0)}", f"{bm.get('syncq_w_pend', 0)} / {bm.get('syncq_w_activ', 0)}",
                 f"{bm.get('asyncq_r_pend', 0)} / {bm.get('asyncq_r_activ', 0)}", f"{bm.get('asyncq_w_pend', 0)} / {bm.get('asyncq_w_activ', 0)}"])
S.append(tbl(['Node', 'Sample', '>Sync read queue, pending / active', '>Sync write queue', '>Async read queue', '>Async write queue'], qrow[:80], 'dt half',
             caption='Pool queue depths (<code>zpool iostat -q</code>). These are instantaneous values, read once every third interval.'))
datasets = sorted({ds for _, _, n in NODES for ds in n['zfs']['job']['objset']})
zspec = [('ZIL commits per second', lambda n, w: num(n['zfs'][w]['zil_commits_s'], 1)), ('Written through the ZIL, GB', lambda n, w: num(n['zfs'][w]['zil_gb'], 2)),
         ('Pool writes (arc_write_bytes), GB', lambda n, w: num(n['zfs'][w]['arc_write_gb'], 1)), ('Pool reads (arc_read_bytes), GB', lambda n, w: num(n['zfs'][w]['arc_read_gb'], 1))]
for ds in datasets:
    zspec.append((f'Dataset {ds} written, GB', lambda n, w, ds=ds: num(n['zfs'][w]['objset'].get(ds, {}).get('written_gb'), 2)))
    zspec.append((f'Dataset {ds} read, GB', lambda n, w, ds=ds: num(n['zfs'][w]['objset'].get(ds, {}).get('read_gb'), 2)))
zspec += [('Transactions assigned per second', lambda n, w: num(n['zfs'][w]['tx_assigned_s'], 0)), ('Write-throttle events (all dmu_tx delay and throttle counters)', lambda n, w: num(sum(n['zfs'][w]['throttle'].values()), 0)),
          ('ARC size, GiB (min – max)', lambda n, w: f"{num(n['zfs'][w]['arc_min_gib'], 1)} – {num(n['zfs'][w]['arc_max_gib'], 1)}"), ('ARC misses', lambda n, w: num(n['zfs'][w]['arc_misses'], 0)),
          ('Window length, s', lambda n, w: num(n['zfs'][w]['span'], 0))]
head = ['ZFS counters (kstat)']
for _, lab, _n in NODES:
    head += [f'>{lab} baseline hour', f'>{lab} job']
S.append(tbl(head, [[lab_] + [f(n, w) for _, _, n in NODES for w in ('base', 'job')] for lab_, f in zspec], 'dt'))
us = lambda v: '–' if v is None else f'{v / 1000:,.0f} µs'
sb = [('Write, total wait', 'total_wait_w'), ('Write, device wait', 'disk_wait_w'), ('Write, sync queue wait', 'syncq_wait_w'), ('Write, async queue wait', 'asyncq_wait_w'), ('Read, total wait', 'total_wait_r'), ('Trim wait', 'trim_wait')]
S.append(tbl(['Average since pool import (zpool iostat -l)'] + [f'>{lab}' for _, lab, _n in NODES], [[lab_] + [us(n['zqueue']['since_boot'].get(k)) for _, _, n in NODES] for lab_, k in sb], 'dt half',
             foot='Without an interval argument <code>zpool iostat -l</code> reports averages since the pool was imported, not for the job.'))
zb = []
if all(n['txg']['base'] and txw(n) for _, _, n in NODES):
    zb.append(f"<b>Transaction groups:</b> during the longest copy a group closed about every {per_node(lambda n: num(txw(n)['open_p50'], 1), ' s')} with {per_node(lambda n: num(txw(n)['dirty_p50'] / 1000, 1), ' GB')} dirty (median) "
              f"and synced in {per_node(lambda n: num(txw(n)['sync_p50'], 0), ' ms')}. In the baseline hour a group stayed open {per_node(lambda n: num(n['txg']['base']['open_p50'], 1), ' s')} and synced in {per_node(lambda n: num(n['txg']['base']['sync_p50'], 0), ' ms')}.")
zb.append(f"<b>Latency:</b> device latency for writes at the 99.9th percentile was {per_node(lambda n: ms(n['zhist']['job']['disk_w']['p999']))} during the job. "
          f"Asynchronous writes that queued for 134 ms or longer: {per_node(lambda n: num(n['zhist']['job']['asyncq_w']['ge134ms'], 0))}; for 1 s or longer: {per_node(lambda n: num(n['zhist']['job']['asyncq_w']['ge1s'], 0))}. "
          f"The longest synchronous-queue wait was in the {per_node(lambda n: ms(n['zhist']['job']['syncq_w']['max']))} bucket.")
zb.append(f"<b>Write throttle:</b> {num(thr_job, 0)} events during the job. Over each node's whole capture the delay counters moved by {per_node(lambda n: num(sum(n['zfs']['capture_throttle'].values()), 0))}; "
          f"since boot they stand at {per_node(lambda n: num(sum(n['zfs']['lifetime_throttle'].values()), 0))}.")
zb.append("<b>Pool health:</b> " + per_node(lambda n: ("ONLINE with zero read, write, checksum and slow-I/O counts in every sample" if n['zstatus']['all_clean'] else "errors or a non-ONLINE state in at least one sample")
                                             + (f" (<code>{E('; '.join(x for x in n['zstatus']['scan'] if x.startswith('scan:')))}</code>)" if any(x.startswith('scan:') for x in n['zstatus']['scan']) else '')) + '.')
S.append('<ul>' + ''.join(f'<li>{x}</li>' for x in zb) + '</ul>' + note('zfs') + '</section>')

# ================================================================ 8 SMART
S.append('<section id="smart"><h2>8. NVMe SMART</h2>')
if drives:
    wt = lambda s: s['last'].get('Warning Comp. Temp. Threshold'); ct = lambda s: s['last'].get('Critical Comp. Temp. Threshold')
    keys = [('Temperature', 'Temperature, last sample, °C'), (None, 'Temperature range in capture, °C'), ('Warning Comp. Temp. Threshold', 'Warning temperature threshold, °C'),
            ('Warning Comp. Temperature Time', 'Time above the warning temperature, min'), ('Critical Comp. Temperature Time', 'Time above the critical temperature, min'),
            ('Thermal Temp. 1 Transition Count', 'Thermal throttle level 1, transitions'), ('Thermal Temp. 1 Total Time', 'Thermal throttle level 1, total s'), ('Thermal Temp. 2 Transition Count', 'Thermal throttle level 2, transitions'),
            ('Thermal Temp. 2 Total Time', 'Thermal throttle level 2, total s'), ('Media and Data Integrity Errors', 'Media and data integrity errors'), ('Error Information Log Entries', 'Error log entries'),
            ('Critical Warning', 'Critical warning flags'), ('Available Spare', 'Available spare, %'), ('Percentage Used', 'Percentage used'), ('Power On Hours', 'Power-on hours'), ('Power Cycles', 'Power cycles'), ('Unsafe Shutdowns', 'Unsafe shutdowns'),
            ('Data Units Written', 'Data written, lifetime, TB'), ('Controller Busy Time', 'Controller busy time, min')]
    srow = [['Model'] + [E(s['model']) for _, _, s in drives], ['Serial number'] + [E(s['serial']) for _, _, s in drives], ['Firmware'] + [E(s['fw']) for _, _, s in drives], ['Overall health'] + [E(s['health']) for _, _, s in drives]]
    for k, lab_ in keys:
        r = [lab_]
        for _, _, s in drives:
            if k is None: r.append(f"{s['min'].get('Temperature', '–')} – {s['max'].get('Temperature', '–')}")
            elif k == 'Data Units Written': r.append(num(s['last'].get(k, 0) * 512000 / 1e12, 0))
            else: r.append(num(s['last'].get(k), 0) if s['last'].get(k) is not None else ('0' if k.startswith('Thermal Temp.') else '–'))   # smartctl omits these lines at zero
        srow.append(r)
    srow.append(['Written during the capture, GB'] + [num((s['last'].get('Data Units Written', 0) - s['first'].get('Data Units Written', 0)) * 512000 / 1e9, 0) for _, _, s in drives])
    srow.append(['Written during the job, GB'] + [num(s['job_delta'].get('Data Units Written', 0) * 512000 / 1e9, 1) for _, _, s in drives])
    srow.append(['Temperature across the job, °C'] + [(f"{s['temp_job'][0]} → {max(s['temp_job'])}" if s['temp_job'] else '–') for _, _, s in drives])
    S.append(tbl(['smartctl -x, last sample'] + [f'>{lab} {dev}' for lab, dev, _ in drives], srow, 'dt',
                 foot='"Thermal throttle level 1 and 2" are the NVMe counters that smartctl prints as <code>Thermal Temp. 1/2 Transition Count</code> and <code>Total Time</code>. All of these counters are lifetime totals.'))
    USAGE = ('Temperature', 'Data Units Read', 'Data Units Written', 'Host Read Commands', 'Host Write Commands', 'Controller Busy Time', 'Power On Hours', 'Namespace 1 Utilization')
    changed = [f'{lab} {dev}: {k} {s["first"].get(k)} → {s["last"][k]}' for lab, dev, s in drives for k in s['last'] if s['last'][k] != s['first'].get(k) and k not in USAGE and not k.startswith('Temperature Sensor')]
    temps = [x for _, _, s in drives for x in s['temp_max5']]
    if temps:
        thr_ = min([wt(s) for _, _, s in drives if wt(s)] or [0])
        y0 = (min(temps) // 10) * 10 - 10; y1 = max(-(-(max(temps) + 5) // 10) * 10, (thr_ // 10 + 1) * 10 if thr_ else 0)
        o0 = min(s['from'] for _, _, s in drives); o1 = max(s['to'] for _, _, s in drives)
        tp = ''
        for key, lab, n in NODES:
            devs = sorted(n['smart'])[:4]
            if not devs: continue
            base_t = n['smart'][devs[0]]['temp_t']
            ser = [{'name': dev, 'v': [n['smart'][dev]['temp_max5'][min(i, len(n['smart'][dev]['temp_max5']) - 1)] for i in range(len(base_t))], 'slot': i + 1} for i, dev in enumerate(devs)]
            tp += line_chart(f'{lab}: drive temperature, highest reading of every 5 minutes', base_t, ser, '°C', o0, o1, ymin=y0, ymax=y1, tfmt='dhm', digits=0,
                             ythresh=(thr_, f'warning threshold {thr_} °C') if thr_ and y0 < thr_ <= y1 else None, xticks=xticks_hours(o0, o1))
        ndev = max(len(n['smart']) for _, _, n in NODES)
        S.append(fig(f'{fno()} NVMe composite temperature over the whole capture (smartctl every third interval). The vertical axis starts at {num(y0, 0)} °C.', tp,
                     legend([(i + 1, f'{["first", "second", "third", "fourth"][i]} NVMe drive', 'line') for i in range(min(ndev, 4))])))
    sb_ = [f"<b>Health:</b> {len(drives)} drives; {sum(1 for _, _, s in drives if s['health'] == 'PASSED')} report PASSED. Media errors: {num(sum(s['last'].get('Media and Data Integrity Errors', 0) for _, _, s in drives), 0)}. "
           + ("Apart from usage counters and temperature, no SMART value changed during the capture." if not changed else "Values that changed during the capture, apart from usage counters and temperature: " + E('; '.join(changed)) + '.')]
    if temps:
        sb_.append(f"<b>Temperature:</b> {num(min(s['min'].get('Temperature', 0) for _, _, s in drives), 0)}–{num(max(s['max'].get('Temperature', 0) for _, _, s in drives), 0)} °C across the capture"
                   + (f", against a warning threshold of {thr_} °C" if thr_ else '') + ". Change across the job: " + E(join_and(f"{lab} {dev} {s['temp_job'][0]} to {max(s['temp_job'])} °C" for lab, dev, s in drives if s['temp_job'])) + '.')
    th = [(lab, dev, s) for lab, dev, s in drives if s['last'].get('Thermal Temp. 1 Transition Count', 0) or s['last'].get('Thermal Temp. 2 Transition Count', 0) or s['last'].get('Warning Comp. Temperature Time', 0)]
    sb_.append("<b>Thermal history:</b> " + ("none of the drives has thermal-throttle transitions or time above the warning temperature." if not th else
               E(join_and(f"{lab} {dev} ({s['last'].get('Warning Comp. Temperature Time', 0)} min above the warning temperature, {s['last'].get('Thermal Temp. 1 Total Time', 0) + s['last'].get('Thermal Temp. 2 Total Time', 0):,} s throttled)" for lab, dev, s in th))
               + ". These are lifetime totals, so they do not say when it happened."))
    el = [(lab, dev, s) for lab, dev, s in drives if s['last'].get('Error Information Log Entries', 0)]
    if el:
        sb_.append("<b>Error log:</b> " + E(join_and(f"{lab} {dev} lists {s['last']['Error Information Log Entries']} entries ({'unchanged' if s['last']['Error Information Log Entries'] == s['first'].get('Error Information Log Entries') else 'rose'} during the capture)" for lab, dev, s in el)) + '.')
    S.append('<ul>' + ''.join(f'<li>{x}</li>' for x in sb_) + '</ul>')
else:
    S.append('<p>The capture holds no <code>smartctl</code> output for NVMe drives (smartmontools was not available on the nodes).</p>')
S.append(note('smart') + '</section>')

# ================================================================ 9 other
ob = []
ob.append("<b>Background writes outside the job:</b> " + per_node(lambda n: E(', '.join(f"{ds} {v['written_mb_s']:.1f} MB/s" for ds, v in sorted(n['zfs']['base']['objset'].items(), key=lambda kv: -kv[1]['written_mb_s']) if v['written_mb_s'] >= 0.05) or 'none'))
          + " (ZFS datasets, baseline hour). Largest writers by process group: "
          + per_node(lambda n: E(', '.join(f"{g} {v / n['procs']['base']['io_span'] * 1000:.1f} MB/s" for g, v in sorted(n['procs']['base']['write_gb'].items(), key=lambda kv: -kv[1])[:2] if v > 0) or 'none')) + '.')
nerr = [(lab, r) for _, lab, n in NODES for r in n['net']['job']['errs']]
berr = [(lab, r) for _, lab, n in NODES for r in n['net']['base']['errs']]
fe = lambda lst: E('; '.join(f"{lab} {r['dev']}: " + ', '.join(f'{k} {r[k]:,}' for k in ('rx_err', 'rx_drop', 'tx_err', 'tx_drop') if r[k]) for lab, r in sorted(lst, key=lambda x: -(x[1]['rx_drop'] + x[1]['rx_err'] + x[1]['tx_err'] + x[1]['tx_drop']))[:6]))
ob.append("<b>Network:</b> interface error and drop counters during the job: " + (fe(nerr) if nerr else 'none') + ". In the baseline hour: " + (fe(berr) if berr else 'none') + '. The purge copy is local to each node.')
ob.append(f"<b>Collector:</b> the longest gap between msu samples was {per_node(lambda n: num(n['overview']['max_gap_s'], 1), ' s')}.")
S.append('<section id="other"><h2>9. Other observations</h2><ul>' + ''.join(f'<li>{x}</li>' for x in ob) + '</ul>' + note('other') + '</section>')

# ================================================================ 10 limits
S.append(f'''<section id="limits"><h2>10. Limits of this capture</h2>
<ul>
<li><b>One run:</b> the measurements come from one run of the job. Section 3 shows how its copy and lock times compare with the other nights in the logs.</li>
<li><b>Resolution:</b> counters are read every {per_node(lambda n: num(n['overview']['median_dt'], 0), ' s')} (three times that for process, <code>zpool</code> and SMART data). A stall of a few seconds appears as a raised average, not as its true length.</li>
<li><b>Layers not instrumented:</b> the capture has no latency for the ext4 file system on the zvol or inside the Longhorn replica processes, which is where a replica lock is spent.</li>
<li><b>Log timing:</b> step times come from container log timestamps, corrected with the message's own 1 s timestamp where a process flushed late.</li>
</ul>{note("limits")}{('<h3>Next steps</h3>' + note("next")) if NOTES.get("next") else ''}</section>''')

# ================================================================ page
here = os.path.dirname(os.path.abspath(__file__))
CSS = open(os.path.join(here, 'rep_page.css')).read()
JSC = open(os.path.join(here, 'rep_page.js')).read()
page = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{E(title)}</title>
<style>{CSS}</style></head>
<body><div class="viz-root"><main>
{"".join(S)}
<footer><p>Generated by the msu-analyst skill (scripts/nightjob). Charts have a data table underneath; hover, or focus a chart and use the arrow keys, for values.</p></footer>
</main><div id="tip" role="status" aria-live="polite" hidden></div></div>
<script>{JSC}</script></body></html>'''
os.makedirs(os.path.dirname(os.path.abspath(OUT)), exist_ok=True)
with open(OUT, 'w') as fh:
    fh.write(page)
print('wrote', OUT, len(page), 'bytes')
