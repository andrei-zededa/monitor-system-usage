#!/usr/bin/env python3
"""Compact view of a Longhorn instance-manager container log.
usage: imsum.py <0.log> <startISO> <endISO> [--grep RE] [--xgrep RE] [--width N]
Collapses repeated messages (same msg text + error) into one line with a count and first/last time."""
import sys, re
a = sys.argv[1:]
path, s, e = a[0], a[1], a[2]
opt = {'--grep': None, '--xgrep': None, '--width': '330'}
i = 3
while i < len(a): opt[a[i]] = a[i+1]; i += 2
g = re.compile(opt['--grep']) if opt['--grep'] else None
xg = re.compile(opt['--xgrep']) if opt['--xgrep'] else None
w = int(opt['--width'])
tag_re = re.compile(r'\[(pvc-[0-9a-f-]+-[er]-[0-9a-f]+)\] ?')
msg_re = re.compile(r'level=(\w+) msg="((?:[^"\\]|\\.)*)"')
err_re = re.compile(r' error="((?:[^"\\]|\\.)*)"')
cur_tag = ''
prev = None; cnt = 0; first = last = ''
def flush():
    if prev is not None:
        t = first[11:23] if cnt == 1 else f"{first[11:23]}..{last[11:23]} x{cnt}"
        print(f"{first[:10]} {t} {prev[:w]}")
with open(path, errors='replace') as fh:
    for line in fh:
        ts = line[:30]
        if ts < s: continue
        if ts > e: break
        body = line.split(' ', 3)[-1].rstrip('\n') if line[31:38].strip() in ('stdout', 'stderr') or ' F ' in line[30:44] else line[31:].rstrip('\n')
        m = tag_re.search(body)
        if m: cur_tag = m.group(1)
        mm = msg_re.search(body)
        if mm:
            er = err_re.search(body)
            key = f"{mm.group(1)[:4]} {mm.group(2)}" + (f" | err={er.group(1)}" if er else '')
        else:
            key = tag_re.sub('', body)
        if g and not g.search(body): continue
        if xg and xg.search(body): continue
        key = (f"[{m.group(1)[4:12]}..{m.group(1)[-4:]}] " if m else '') + key
        if key == prev:
            cnt += 1; last = ts
        else:
            flush(); prev = key; cnt = 1; first = last = ts
flush()
