"""Small SVG chart helpers for the nightly-job report (no external libraries).

Every chart is an inline <svg> written against CSS custom properties (palette in rep_page.css), plus a
JSON payload that rep_page.js uses for the crosshair / tooltip, and a <details> table twin.
"""
import datetime as dt
import html
import json
import math

esc = html.escape
W, H = 560, 232
ML, MR, MT, MB = 46, 14, 14, 26
_uid = [0]


def uid(p='c'):
    _uid[0] += 1
    return '%s%d' % (p, _uid[0])


def hm(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%H:%M')


def hms(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%H:%M:%S')


def dhm(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%-d %b %H:%M')


def xticks_hours(t0, t1):
    """Ticks for a multi-hour span: HH:00, with the date added once the span passes 36 hours."""
    span = t1 - t0
    step = next((s * 3600 for s in (1, 2, 3, 4, 6, 12, 24, 48) if span / (s * 3600) <= 7), 48 * 3600)
    fmt = '%H:%M' if span <= 36 * 3600 else '%-d %b %H:%M'
    out = []
    t = math.ceil(t0 / step) * step
    while t <= t1 + 1:
        out.append((t, dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime(fmt)))
        t += step
    return out


def num(v, d=None):
    """Human number: thousands separators, sensible decimals."""
    if v is None:
        return '–'
    a = abs(v)
    if d is None:
        d = 0 if a >= 100 else (1 if a >= 10 else 2)
    s = f'{v:,.{d}f}'
    return s


def nice(vmax, n=4):
    if vmax <= 0:
        return 1.0, 1.0
    raw = vmax / n
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            step = m * mag
            break
    top = math.ceil(vmax / step - 1e-9) * step
    return step, top


def _ticklabel(v, step):
    if step >= 1:
        return f'{v:,.0f}'
    if step >= 0.1:
        return f'{v:,.1f}'
    return f'{v:,.2f}'


def _frame(t0, t1, ymin, ymax, step, xticks, band=None, h=H, band_label='job', ythresh=None):
    """Axes, gridlines, optional job band. Returns (svg fragments, x(), y())."""
    pw, ph = W - ML - MR, h - MT - MB
    x = lambda t: ML + (t - t0) / (t1 - t0) * pw
    y = lambda v: MT + ph - (v - ymin) / (ymax - ymin) * ph
    o = []
    if band:
        bx0, bx1 = x(max(band[0], t0)), x(min(band[1], t1))
        o.append(f'<rect class="band" x="{bx0:.1f}" y="{MT}" width="{max(bx1 - bx0, 1):.1f}" height="{ph}"/>')
        if band_label:
            o.append(f'<text class="bandl" x="{bx0 + 1:.1f}" y="{MT - 4}">{esc(band_label)}</text>')
    v = ymin
    while v <= ymax + 1e-9:
        yy = y(v)
        cls = 'axis' if abs(v - ymin) < 1e-9 else 'grid'
        o.append(f'<line class="{cls}" x1="{ML}" x2="{W - MR}" y1="{yy:.1f}" y2="{yy:.1f}"/>')
        o.append(f'<text class="tick" x="{ML - 6}" y="{yy + 3.5:.1f}" text-anchor="end">{_ticklabel(v, step)}</text>')
        v += step
    for tt, lab in xticks:
        xx = x(tt)
        o.append(f'<line class="axis" x1="{xx:.1f}" x2="{xx:.1f}" y1="{MT + ph}" y2="{MT + ph + 4}"/>')
        o.append(f'<text class="tick" x="{xx:.1f}" y="{h - 8}" text-anchor="middle">{esc(lab)}</text>')
    if ythresh:
        yy = y(ythresh[0])
        o.append(f'<line class="thresh" x1="{ML}" x2="{W - MR}" y1="{yy:.1f}" y2="{yy:.1f}"/>')
        o.append(f'<text class="bandl" x="{W - MR - 2}" y="{yy - 4:.1f}" text-anchor="end">{esc(ythresh[1])}</text>')
    return o, x, y


def xticks_minutes(t0, t1, every=None):
    """HH:MM ticks; the step grows with the span so that labels never crowd."""
    if every is None:
        span = t1 - t0
        every = next((s for s in (60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400) if span / s <= 7), 86400)
    out = []
    t = math.ceil(t0 / every) * every
    while t <= t1 + 1:
        out.append((t, hm(t)))
        t += every
    return out


def table_twin(t, series, unit, tfmt=hms, digits=None):
    rows = []
    hdr = '<tr><th>Time (UTC)</th>' + ''.join(f'<th>{esc(s["name"])}</th>' for s in series) + '</tr>'
    for i, tt in enumerate(t):
        rows.append('<tr><td>' + tfmt(tt) + '</td>' + ''.join(f'<td class="n">{num(s["v"][i], digits)}</td>' for s in series) + '</tr>')
    return (f'<details class="twin"><summary>Data table ({esc(unit)})</summary><div class="tw"><table class="dt">'
            f'<thead>{hdr}</thead><tbody>{"".join(rows)}</tbody></table></div></details>')


def line_chart(title, t, series, unit, t0, t1, band=None, stacked=False, ymax=None, ymin=0.0, xticks=None, area=False,
               tfmt='hms', label_max=None, h=H, markers=False, ythresh=None, digits=None, band_label='job', tabletimes=None):
    """series: [{'name', 'v': [...], 'slot': 1..4}]. Returns one panel (<div class="panel">)."""
    cid = uid()
    vals = [v for s in series for v in s['v'] if v is not None]
    if stacked:
        tops = [sum((s['v'][i] or 0) for s in series) for i in range(len(t))]
        vmax = max(tops) if tops else 1
    else:
        vmax = max(vals) if vals else 1
    if ymax is None:
        step, top = nice(max(vmax - ymin, 1e-9))
        top = ymin + top
    else:
        step, _ = nice(ymax - ymin)
        top = ymax
    o, x, y = _frame(t0, t1, ymin, top, step, xticks or xticks_minutes(t0, t1), band, h, band_label, ythresh)
    base = [0.0] * len(t)
    for s in series:
        v = [(a if a is not None else 0.0) for a in s['v']]
        if stacked:
            up = [b + a for a, b in zip(v, base)]
            pts_up = ' '.join(f'{x(tt):.1f},{y(u):.1f}' for tt, u in zip(t, up))
            pts_dn = ' '.join(f'{x(tt):.1f},{y(b):.1f}' for tt, b in reversed(list(zip(t, base))))
            o.append(f'<polygon class="fill s{s["slot"]}" points="{pts_up} {pts_dn}"/>')
            o.append(f'<polyline class="ln thin s{s["slot"]}" points="{pts_up}"/>')
            base = up
        else:
            pts = ' '.join(f'{x(tt):.1f},{y(a):.1f}' for tt, a in zip(t, v))
            if area:
                o.append(f'<polygon class="wash s{s["slot"]}" points="{x(t[0]):.1f},{y(ymin):.1f} {pts} {x(t[-1]):.1f},{y(ymin):.1f}"/>')
            o.append(f'<polyline class="ln s{s["slot"]}" points="{pts}"/>')
            if markers:
                for tt, a in zip(t, v):
                    o.append(f'<circle class="dot s{s["slot"]}" cx="{x(tt):.1f}" cy="{y(a):.1f}" r="2.2"/>')
    if label_max is not None:
        s = series[label_max['series']]
        i = max(range(len(t)), key=lambda k: (s['v'][k] or 0) if not stacked else tops[k])
        val = tops[i] if stacked else s['v'][i]
        xx, yy = x(t[i]), y(val)
        anchor = 'start' if xx < W - 150 else 'end'
        dx = 8 if anchor == 'start' else -8
        o.append(f'<circle class="mk s{s["slot"] if not stacked else series[-1]["slot"]}" cx="{xx:.1f}" cy="{yy:.1f}" r="4"/>')
        o.append(f'<text class="dl" x="{xx + dx:.1f}" y="{max(yy + 4, MT + 10):.1f}" text-anchor="{anchor}">{esc(label_max["fmt"](val, t[i]))}</text>')
    o.append(f'<line class="xh" x1="0" x2="0" y1="{MT}" y2="{h - MB}" visibility="hidden"/>')
    payload = {'t': t, 's': [{'n': s['name'], 'slot': s['slot'], 'v': s['v']} for s in series], 'u': unit, 'x0': ML, 'x1': W - MR, 't0': t0, 't1': t1,
               'tf': tfmt, 'tot': bool(stacked), 'd': digits}
    tf = hms if tfmt == 'hms' else dhm
    return (f'<div class="panel"><div class="ptitle">{esc(title)}</div>'
            f'<svg class="chart lc" viewBox="0 0 {W} {h}" role="img" aria-label="{esc(title)}" tabindex="0" data-c="{cid}">{"".join(o)}</svg>'
            f'<script type="application/json" id="{cid}">{json.dumps(payload, separators=(",", ":"))}</script>'
            f'{table_twin(tabletimes or t, series, unit, tf, digits)}</div>')


def legend(items):
    """items: [(slot or css class, label, kind)] kind: 'line' | 'rect'"""
    if len(items) < 2:
        return ''
    return '<div class="legend">' + ''.join(f'<span class="li"><span class="key {k} s{slot}"></span>{esc(lab)}</span>' for slot, lab, k in items) + '</div>'


def heatmap(title, t, rows, vmax=60.0, band=None, rowlabel='CPU'):
    """rows: list of per-row value lists (row 0 at top)."""
    cid = uid('h')
    n, m = len(rows), len(t)
    ml, mt, mb = 34, 6, 24
    ph = n * 4.0
    h = mt + ph + mb
    cw = (W - ml - MR) / m
    o = []
    for r, vals in enumerate(rows):
        for c, v in enumerate(vals):
            q = min(12, int((v or 0) / vmax * 13)) if (v or 0) < vmax else 12
            if q == 0:
                continue
            o.append(f'<rect class="hq{q}" x="{ml + c * cw:.1f}" y="{mt + r * 4:.1f}" width="{cw + 0.3:.1f}" height="4.2"/>')
    o.insert(0, f'<rect class="hq0" x="{ml}" y="{mt}" width="{W - ml - MR}" height="{ph}"/>')
    for r in range(0, n, 8):
        o.append(f'<text class="tick" x="{ml - 5}" y="{mt + r * 4 + 5:.1f}" text-anchor="end">{r}</text>')
    o.append(f'<text class="tick" x="{ml - 5}" y="{mt + (n - 1) * 4 + 4:.1f}" text-anchor="end">{n - 1}</text>')
    t0, t1 = t[0], t[-1]
    for tt, lab in xticks_minutes(t0, t1):
        i = min(range(m), key=lambda k: abs(t[k] - tt))
        xx = ml + (i + 0.5) * cw
        o.append(f'<line class="axis" x1="{xx:.1f}" x2="{xx:.1f}" y1="{mt + ph}" y2="{mt + ph + 4}"/>')
        o.append(f'<text class="tick" x="{xx:.1f}" y="{h - 7}" text-anchor="middle">{esc(lab)}</text>')
    if band:
        i0 = min(range(m), key=lambda k: abs(t[k] - band[0])); i1 = min(range(m), key=lambda k: abs(t[k] - band[1]))
        o.append(f'<line class="bandedge" x1="{ml + i0 * cw:.1f}" x2="{ml + (i1 + 1) * cw:.1f}" y1="{mt + ph + 1.5}" y2="{mt + ph + 1.5}"/>')
    o.append(f'<rect class="hover" x="0" y="0" width="0" height="0" visibility="hidden"/>')
    payload = {'t': t, 'rows': rows, 'ml': ml, 'mt': mt, 'cw': cw, 'ch': 4.0, 'lab': rowlabel, 'u': '% busy'}
    maxrow = [max(r) for r in rows]
    cells = ''.join(f'<tr><td>{rowlabel} {i}</td><td class="n">{num(v, 0)}</td></tr>' for i, v in enumerate(maxrow))
    twin = (f'<details class="twin"><summary>Data table (busiest 10 s of each {rowlabel} in the window, % busy)</summary><div class="tw"><table class="dt">'
            f'<thead><tr><th>{rowlabel}</th><th>Max % busy</th></tr></thead><tbody>{cells}</tbody></table></div></details>')
    return (f'<div class="panel"><div class="ptitle">{esc(title)}</div>'
            f'<svg class="chart hm" viewBox="0 0 {W} {h:.0f}" role="img" aria-label="{esc(title)}" tabindex="0" data-c="{cid}">{"".join(o)}</svg>'
            f'<script type="application/json" id="{cid}">{json.dumps(payload, separators=(",", ":"))}</script>{twin}</div>')


def scale_legend(vmax, unit='% busy'):
    cells = ''.join(f'<span class="sw hq{q}"></span>' for q in range(13))
    return f'<div class="legend"><span class="li">0</span><span class="ramp">{cells}</span><span class="li">{vmax:.0f} {esc(unit)} or more</span></div>'


def hbars(title, items, unit, vmax=None, fmt=None):
    """items: [(label, value, extra text, tooltip)] ranked horizontal bars, one hue."""
    lw, rh, bh = 150, 26, 12
    vmax = vmax or max(v for _, v, _, _ in items) or 1
    h = len(items) * rh + 8
    pw = W - lw - 190
    o = [f'<line class="axis" x1="{lw}" x2="{lw}" y1="2" y2="{h - 4}"/>']
    for i, (lab, v, extra, tip) in enumerate(items):
        yy = 6 + i * rh
        bw = max(v / vmax * pw, 1.5)
        r = min(4, bw / 2)
        path = f'M{lw},{yy} h{bw - r:.1f} a{r},{r} 0 0 1 {r},{r} v{bh - 2 * r} a{r},{r} 0 0 1 -{r},{r} h-{bw - r:.1f} z'
        o.append(f'<text class="rl" x="{lw - 8}" y="{yy + bh - 2}" text-anchor="end">{esc(lab)}</text>')
        o.append(f'<path class="bar s1" d="{path}" data-tip="{esc(tip)}" tabindex="0"/>')
        o.append(f'<rect class="hit" x="{lw}" y="{yy - 6}" width="{W - lw}" height="{rh}" data-tip="{esc(tip)}"/>')
        if v == 0 and extra.startswith('(no '):
            o.append(f'<text class="dl" x="{lw + bw + 6:.1f}" y="{yy + bh - 2}"><tspan class="sub">{esc(extra.strip("()"))}</tspan></text>')
        else:
            o.append(f'<text class="dl" x="{lw + bw + 6:.1f}" y="{yy + bh - 2}">{esc((fmt or num)(v))} {esc(unit)}<tspan class="sub"> {esc(extra)}</tspan></text>')
    return (f'<div class="panel"><div class="ptitle">{esc(title)}</div>'
            f'<svg class="chart" viewBox="0 0 {W} {h}" role="img" aria-label="{esc(title)}">{"".join(o)}</svg></div>')


def columns(title, cats, unit, wide=1120, h=250, thresh=None, ymax=None):
    """cats: [{'label', 'v', 'tick': str|None, 'cap': str|None, 'mark': None|'multi'|'one', 'tip'}] vertical bars, one hue."""
    ml, mr, mt, mb = 46, 10, 26, 40
    pw, ph = wide - ml - mr, h - mt - mb
    step, top = nice(ymax or max((c['v'] or 0) for c in cats))
    bandw = pw / len(cats)
    bw = min(14, bandw - 4)
    y = lambda v: mt + ph - v / top * ph
    o = []
    v = 0
    while v <= top + 1e-9:
        o.append(f'<line class="{"axis" if v == 0 else "grid"}" x1="{ml}" x2="{wide - mr}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')
        o.append(f'<text class="tick" x="{ml - 6}" y="{y(v) + 3.5:.1f}" text-anchor="end">{v:,.0f}</text>')
        v += step
    if thresh:
        o.append(f'<line class="thresh" x1="{ml}" x2="{wide - mr}" y1="{y(thresh[0]):.1f}" y2="{y(thresh[0]):.1f}"/>')
        if thresh[1]:
            o.append(f'<text class="bandl" x="{ml + 4}" y="{y(thresh[0]) - 4:.1f}">{esc(thresh[1])}</text>')
    for i, c in enumerate(cats):
        cx = ml + (i + 0.5) * bandw
        if c['v'] is None:
            o.append(f'<rect class="hit" x="{cx - bandw / 2:.1f}" y="{mt - 20}" width="{bandw:.1f}" height="{ph + 20}" data-tip="{esc(c["tip"])}" tabindex="0"/>')
            if c.get('tick'):
                o.append(f'<text class="tick" x="{cx:.1f}" y="{h - 22}" text-anchor="middle">{esc(c["tick"])}</text>')
                if c.get('tick2'):
                    o.append(f'<text class="tick" x="{cx:.1f}" y="{h - 9}" text-anchor="middle">{esc(c["tick2"])}</text>')
            continue
        bh = max(min(c['v'], top) / top * ph, 1.5)
        r = min(4, bw / 2, bh)
        x0 = cx - bw / 2
        path = f'M{x0:.1f},{mt + ph} v-{bh - r:.1f} a{r},{r} 0 0 1 {r},-{r} h{bw - 2 * r:.1f} a{r},{r} 0 0 1 {r},{r} v{bh - r:.1f} z'
        o.append(f'<path class="bar s1" d="{path}"/>')
        if c.get('cap'):
            o.append(f'<text class="dl" x="{cx:.1f}" y="{y(min(c["v"], top)) - 16:.1f}" text-anchor="middle">{esc(c["cap"])}</text>')
        if c.get('mark') == 'multi':
            yy = y(min(c['v'], top)) - 6
            o.append(f'<path class="crit" d="M{cx - 4.5:.1f},{yy + 3:.1f} L{cx + 4.5:.1f},{yy + 3:.1f} L{cx:.1f},{yy - 5:.1f} z"/>')
        elif c.get('mark') == 'one':
            o.append(f'<circle class="one" cx="{cx:.1f}" cy="{y(min(c["v"], top)) - 6:.1f}" r="3"/>')
        if c.get('tick'):
            o.append(f'<text class="tick" x="{cx:.1f}" y="{h - 22}" text-anchor="middle">{esc(c["tick"])}</text>')
            if c.get('tick2'):
                o.append(f'<text class="tick" x="{cx:.1f}" y="{h - 9}" text-anchor="middle">{esc(c["tick2"])}</text>')
        o.append(f'<rect class="hit" x="{cx - bandw / 2:.1f}" y="{mt - 20}" width="{bandw:.1f}" height="{ph + 20}" data-tip="{esc(c["tip"])}" tabindex="0"/>')
    return (f'<div class="panel wide"><div class="ptitle">{esc(title)}</div>'
            f'<svg class="chart" viewBox="0 0 {wide} {h}" role="img" aria-label="{esc(title)}">{"".join(o)}</svg></div>')


def gantt(title, rows, t0, t1, wide=1120):
    """rows: [{'label', 'lanes': [{'name', 'segs': [(start, end, slot, tip)]}]}]"""
    lanew = max((len(l['name']) for r in rows for l in r['lanes']), default=2) * 5.6 + 12
    labw = max((len(r['label']) for r in rows), default=10) * 6.6 + 12
    nl = max((len(r['lanes']) for r in rows), default=2)
    lh = 8
    lw, rh = min(labw + lanew, 420), max(30, nl * (lh + 3) + 8)
    mt, mb = 8, 26
    h = mt + len(rows) * rh + mb
    pw = wide - lw - 16
    x = lambda t: lw + (t - t0) / (t1 - t0) * pw
    o = []
    step = next((s for s in (10, 20, 30, 60, 120, 300, 600, 900, 1800) if (t1 - t0) / s <= 12), 3600)
    tt = math.ceil(t0 / step) * step
    while tt <= t1 + 0.1:
        xx = x(tt)
        o.append(f'<line class="grid" x1="{xx:.1f}" x2="{xx:.1f}" y1="{mt}" y2="{h - mb}"/>')
        o.append(f'<text class="tick" x="{xx:.1f}" y="{h - 8}" text-anchor="middle">{hms(tt)}</text>')
        tt += step
    for i, r in enumerate(rows):
        y0 = mt + i * rh
        o.append(f'<text class="rl" x="{lw - lanew - 4:.0f}" y="{y0 + rh / 2 + 3:.0f}" text-anchor="end">{esc(r["label"])}</text>')
        for j, lane in enumerate(r['lanes']):
            yy = y0 + 5 + j * (lh + 3)
            o.append(f'<text class="lane" x="{lw - 8}" y="{yy + 7}" text-anchor="end">{esc(lane["name"])}</text>')
            for (a, b, slot, tip) in lane['segs']:
                w = max(x(b) - x(a), 2.0)
                o.append(f'<rect class="seg s{slot}" x="{x(a):.1f}" y="{yy}" width="{w:.1f}" height="{lh}" rx="2" data-tip="{esc(tip)}" tabindex="0"/>')
    return (f'<div class="panel wide"><div class="ptitle">{esc(title)}</div>'
            f'<svg class="chart" viewBox="0 0 {wide} {h}" role="img" aria-label="{esc(title)}">{"".join(o)}</svg></div>')
