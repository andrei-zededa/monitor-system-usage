#!/usr/bin/env bash
# Fetches the results of a finished run:  collect.sh <run_name>
set -euo pipefail
RUN=${1:?run name}
HERE=$(cd "$(dirname "$0")/.." && pwd)
S="ssh -F $HERE/ssh_config"
OUT=$HERE/results/$RUN
NODE_OUT=/run/msu-overhead/$RUN
MSU_DIR=/persist/msu-collect
for n in n1 n2 n3; do
  mkdir -p "$OUT/$n"
  $S $n "test -f $NODE_OUT/DONE" || echo "WARNING: $n has no DONE marker yet"
  # msuindex is installed on the node by run_measure.sh
  $S $n "gzip -c $NODE_OUT/samples.jsonl" > "$OUT/$n/samples.jsonl.gz"
  for f in phases.tsv meta.json msuohead.log launch.log msu-collect.pid; do $S $n "cat $NODE_OUT/$f 2>/dev/null" > "$OUT/$n/$f" || true; done
  $S $n "cat $MSU_DIR/msu-collect.log" > "$OUT/$n/msu-collect.log"
  # index every output segment, oldest first
  $S $n "cd $MSU_DIR && for f in \$(ls -r msu.cbor.[0-9]* 2>/dev/null) msu.cbor; do ./msuindex \$f; done | gzip -c" > "$OUT/$n/index.tsv.gz"
  $S $n "
    echo date=\$(date -u +%s)
    echo rootfs_df: \$(df -k / | tail -1)
    echo persist_df: \$(df -k /persist | tail -1)
    echo tools_after: \$(for c in fio ethtool tc bridge getconf; do printf '%s=%s ' \$c \$(command -v \$c || echo -); done)
    echo apk_installed_after=\$(apk info 2>/dev/null | wc -l)
    echo upper_du_kb=\$(du -sk /hostfs/containers/services/debug/tmp/upper 2>/dev/null | cut -f1)
    echo msu_files: \$(ls -la $MSU_DIR | tr '\n' ';')
    echo msu_pid=\$(cat $NODE_OUT/msu-collect.pid) state=\$(grep State /proc/\$(cat $NODE_OUT/msu-collect.pid)/status | cut -f2)
    echo qemu_like: \$(grep -l -i qemu /proc/[0-9]*/comm 2>/dev/null | while read f; do cat \$f; done | sort | uniq -c | tr '\n' ';')
    echo interfaces=\$(ls /sys/class/net | wc -l) procs=\$(ls -d /proc/[0-9]* | wc -l) memcg_dirs=\$(find /sys/fs/cgroup/memory -name memory.stat | wc -l)
  " > "$OUT/$n.context_after.txt" 2>&1
  echo "$n: $(zcat "$OUT/$n/samples.jsonl.gz" | wc -l) samples, $(zcat "$OUT/$n/index.tsv.gz" | wc -l) index lines"
done
$S target "gzip -c /tmp/msu-overhead/$RUN.host.txt" > "$OUT/host.txt.gz"
echo "host: $(zcat "$OUT/host.txt.gz" | grep -c '^T ') ticks"
