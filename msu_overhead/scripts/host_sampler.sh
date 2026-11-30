#!/usr/bin/env bash
# Runs on the zedamigo target (the hypervisor host). Every PERIOD seconds it
# records, for each node VM's QEMU process, the per-thread CPU counters and
# the process I/O counters, plus the host /proc/diskstats lines of the block
# devices backing the nodes. Raw text only; interpretation happens offline.
#
#   host_sampler.sh <outfile> <duration_s> <period_s> <name=pid=blockdev[,blockdev...]>...
set -u
out=$1; dur=$2; period=$3; shift 3
end=$(( $(date +%s) + dur ))
devs=()
: > "$out"
for spec in "$@"; do
  IFS='=' read -r name _ devlist <<<"$spec"
  for dev in ${devlist//,/ }; do
    k=$(basename "$(readlink -f "$dev")")
    devs+=("$k")
    echo "M $name $dev $k" >> "$out"   # which kernel device backs which node
  done
done
pat=$(IFS='|'; echo "${devs[*]}")
while [ "$(date +%s)" -lt "$end" ]; do
  {
    echo "T $(date +%s.%N)"
    for spec in "$@"; do
      IFS='=' read -r name pid dev <<<"$spec"
      echo "P $name $pid"
      cat /proc/"$pid"/task/*/stat 2>/dev/null | sed 's/^/S /'
      tr '\n' ' ' < /proc/"$pid"/io | sed 's/^/I /'; echo
    done
    grep -E " ($pat) " /proc/diskstats | sed 's/^/D /'
  } >> "$out"
  sleep "$period"
done
echo "E $(date +%s.%N)" >> "$out"
