#!/usr/bin/env bash
# Starts one phase-aligned msu-collect overhead measurement on the three cluster
# nodes plus the host-side sampler on the zedamigo target. Everything it starts
# is detached; this script returns as soon as the run is scheduled.
#
#   run_measure.sh <run_name> [base_s init_s win_s cycles [extra msu-collect flags]]
#
# e.g.  run_measure.sh run2 300 300 300 3 -k3s
#
# The binaries in ../bin are copied to the nodes first. An msu-collect that is
# already running on a node is stopped (the baseline needs it gone) and its
# capture is kept under archive-<utc time>-msu.cbor*. msu-collect itself is
# then started by msuohead on each node at T0+base and is left running when
# the schedule ends.
set -euo pipefail
RUN=${1:?run name}
BASE=${2:-300}; INIT=${3:-300}; WIN=${4:-300}; CYCLES=${5:-3}
MSU_EXTRA="${*:6}"
HERE=$(cd "$(dirname "$0")/.." && pwd)
S="ssh -F $HERE/ssh_config"
OUT=$HERE/results/$RUN
mkdir -p "$OUT"

MSU_DIR=/persist/msu-collect

# --- binaries: one compressed upload to the target, then fanned out from there
# (the nodes are reached through the target anyway, and this sends each binary
# over the WAN once instead of three times)
#
# BIN_ON_TARGET=<dir on the target> skips the upload and uses binaries that are
# already there, e.g. built on the target from an uploaded source tarball when
# the link towards the target is too slow for the binaries themselves.
TBIN=${BIN_ON_TARGET:-/tmp/msu-overhead/bin}
if [ -z "${BIN_ON_TARGET:-}" ]; then
  $S target "mkdir -p $TBIN"
  for b in msu-collect msuohead msuindex; do
    gzip -9 -c "$HERE/bin/$b" | $S target "gunzip -c > $TBIN/$b && chmod 755 $TBIN/$b"
    want=$(sha256sum "$HERE/bin/$b" | cut -d' ' -f1)
    got=$($S target "sha256sum $TBIN/$b | cut -d' ' -f1")
    [ "$want" = "$got" ] || { echo "upload of $b is corrupt"; exit 1; }
  done
fi
$S target "cd $TBIN && sha256sum msu-collect msuohead msuindex" > "$OUT/binaries.sha256"
NODE_SSH="ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o BatchMode=yes"

# --- per node: install the binaries, stop a running msu-collect, archive its capture
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
for n in n1 n2 n3; do
  port=$(awk -v h="$n" '$1=="Host" && $2==h {f=1; next} $1=="Host" {f=0} f && $1=="Port" {print $2}' "$HERE/ssh_config")
  # Agent forwarding is needed for the hop to the node; a multiplexed session would
  # reuse a master connection that was opened without it.
  $S -o ControlMaster=no -o ControlPath=none -A target "for b in msu-collect msuohead msuindex; do $NODE_SSH -p $port root@localhost \"mkdir -p $MSU_DIR && cat > $MSU_DIR/\$b.new && chmod 755 $MSU_DIR/\$b.new && mv $MSU_DIR/\$b.new $MSU_DIR/\$b\" < $TBIN/\$b; done"
  $S $n "
    for p in \$(pgrep -x msu-collect); do
      kill -CONT \$p 2>/dev/null; kill -TERM \$p 2>/dev/null
      i=0; while [ -d /proc/\$p ] && [ \$i -lt 20 ]; do sleep 1; i=\$((i+1)); done
      [ -d /proc/\$p ] && kill -KILL \$p
      echo \"$n: stopped msu-collect pid \$p\"
    done
    cd $MSU_DIR && for f in msu.cbor msu.cbor.[0-9]*; do [ -e \"\$f\" ] && mv \"\$f\" \"archive-$STAMP-\$f\"; done
    echo \"$n: \$($MSU_DIR/msu-collect -version) installed; files: \$(ls $MSU_DIR | tr '\\n' ' ')\""
done

TOTAL=$(( BASE + INIT + WIN * (2 * CYCLES + 1) ))
T0=$(( $(date +%s) + 60 ))
echo "run=$RUN t0=$T0 ($(date -u -d @$T0 +%T)Z) total=${TOTAL}s end=$(date -u -d @$((T0 + TOTAL)) +%T)Z" | tee "$OUT/run.txt"
echo "base=$BASE init=$INIT win=$WIN cycles=$CYCLES" >> "$OUT/run.txt"

MSU_CMD="$MSU_DIR/msu-collect -interval 10${MSU_EXTRA:+ $MSU_EXTRA} -o $MSU_DIR/msu.cbor -max-size 200M -max-files 3"
echo "msu_cmd=$MSU_CMD" >> "$OUT/run.txt"
CG=eve/services/debug/msu-collect
NODE_OUT=/run/msu-overhead/$RUN

# --- host-side sampler (QEMU per-thread CPU + per-LV diskstats) -------------
$S target "mkdir -p /tmp/msu-overhead"
$S target "cat > /tmp/msu-overhead/host_sampler.sh && chmod +x /tmp/msu-overhead/host_sampler.sh" < "$HERE/scripts/host_sampler.sh"
SPECS=$($S target '
  for n in 001 002 003; do
    pid=$(pgrep -f "qemu-system-x86_64 --name guest=ENODE_${n}_mo9" | head -1)
    dev=$(tr "\0" "\n" < /proc/$pid/cmdline | grep -o -E "file=/dev/vg_nvme[0-9]/reserve[0-9]" | cut -d= -f2 | paste -sd, -)
    printf "n%d=%s=%s " "${n#00}" "$pid" "$dev"
  done')
echo "host_specs=$SPECS" | tee -a "$OUT/run.txt"
$S target "setsid nohup /tmp/msu-overhead/host_sampler.sh /tmp/msu-overhead/$RUN.host.txt $(( TOTAL + 90 )) 2 $SPECS </dev/null >/tmp/msu-overhead/$RUN.host.log 2>&1 &"

# --- per-node: static context snapshot + detached msuohead -------------------
for n in n1 n2 n3; do
  $S $n "
    echo host=\$(hostname) date=\$(date -u +%s) uptime=\$(cut -d' ' -f1 /proc/uptime)
    echo eve=\$(cat /run/eve-release 2>/dev/null) kernel=\$(uname -r)
    echo ncpu=\$(grep -c ^processor /proc/cpuinfo) debug_cpuset=\$(cat /sys/fs/cgroup/cpuset/eve/services/debug/cpuset.cpus) memtotal_kb=\$(awk '/MemTotal/{print \$2}' /proc/meminfo)
    echo interfaces=\$(ls /sys/class/net | wc -l) procs=\$(ls -d /proc/[0-9]* | wc -l) threads=\$(cut -d' ' -f4 /proc/loadavg | cut -d/ -f2)
    echo memcg_dirs=\$(find /sys/fs/cgroup/memory -name memory.stat | wc -l) cpucg_dirs=\$(find /sys/fs/cgroup/cpu -name cpu.stat | wc -l)
    echo qemu_procs=\$(grep -l '^qemu-system' /proc/[0-9]*/comm 2>/dev/null | wc -l)
    echo eve_services_mem_limit=\$(cat /sys/fs/cgroup/memory/eve/services/memory.limit_in_bytes) usage=\$(cat /sys/fs/cgroup/memory/eve/services/memory.usage_in_bytes) failcnt=\$(cat /sys/fs/cgroup/memory/eve/services/memory.failcnt)
    echo rootfs_df: \$(df -k / | tail -1)
    echo persist_df: \$(df -k /persist | tail -1)
    echo tools_before: \$(for c in fio ethtool tc bridge getconf; do printf '%s=%s ' \$c \$(command -v \$c || echo -); done)
    echo apk_installed_before=\$(apk info 2>/dev/null | wc -l)
    echo loadavg=\$(cat /proc/loadavg)
  " > "$OUT/$n.context.txt" 2>&1
  $S $n "mkdir -p $NODE_OUT && setsid nohup $MSU_DIR/msuohead -t0 $T0 -base ${BASE}s -init ${INIT}s -win ${WIN}s -cycles $CYCLES \
      -outdir $NODE_OUT \
      -cgroups /sys/fs/cgroup/cpuacct/$CG,/sys/fs/cgroup/memory/$CG,/sys/fs/cgroup/blkio/$CG \
      -watch /sys/fs/cgroup/memory/eve/services,/sys/fs/cgroup/memory/eve/services/debug,/sys/fs/cgroup/cpuacct/eve/services/debug \
      -statfs /,/persist -files '$MSU_DIR/msu.cbor*' -msu-log $MSU_DIR/msu-collect.log \
      -- $MSU_CMD </dev/null >$NODE_OUT/launch.log 2>&1 &
    sleep 1; pgrep -f 'msuohead -t0 $T0' >/dev/null && echo '$n: msuohead scheduled' || { echo '$n: msuohead NOT running'; cat $NODE_OUT/launch.log; }"
done
echo "$T0 $TOTAL" > "$OUT/t0"
