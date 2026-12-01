## How it's organized

`msu-collect` records every data point as a CBOR sample tagged with `section`, `cmd` (canonical string like `cat /proc/stat`), `ns`, `seq`, timestamp, stdout, and an error string. Three sections (`pkg/msucollect/collector.go:190`):

| Section | Cadence                                          | Meaning                          |
| ------- | ------------------------------------------------ | -------------------------------- |
| `init`  | Once, before the loop (`seq=0`)                  | Static inventory + fio benchmark |
| `A`     | Every 3rd interval (`seq%3==0`) → 30s at default | Network/config-heavy, expensive  |
| `B`     | Every interval → 10s default                     | CPU/mem/IO counters              |

Defaults: `-interval 10`, `-flush-interval 6` (disk flush every 60s), `-n` namespace list empty, `-ping` target list empty (`-ping-interval 100ms`, `-ping-timeout 500ms`), output rotation off (`-max-size 0`; when enabled, `-max-files 3` files are kept), `-k3s` off.

## Header (written once per output file, not a command)

From `/proc/sys/kernel/{hostname,ostype,osrelease,version}`, plus `getconf CLK_TCK` (HZ), `getconf PAGESIZE` (PSZ), detected cgroup version, interval, flush-every-N, the collector's own argv, a `segment` counter (0 for the first output file, +1 on every `-max-size` rotation), and environment variables — `filtered` by default, dropping names matching `TOKEN|KEY|SECRET|PASS|AUTH|CRED|COOK` (`run.go:17`).

## `init` section — once at startup

Collected once. With `-max-size` rotation the same outputs are replayed (not re-run) at the start of every new output file, keeping their original timestamps.

```
apk add --no-cache musl-utils iproute2 ethtool fio smartmontools   (best-effort, side effect only, not recorded)
lscpu
lscpu -e
lsmem
dmidecode
lspci -vv
sh -c '<fio 60s 4k randwrite against /persist/vault>'
sh -c '<fio 60s 4k randwrite against $HOME>'
lsblk -a -o NAME,KNAME,MAJ:MIN,TYPE,SIZE,ROTA,FSTYPE,MOUNTPOINT
ethtool -i <intf>                                    (per interface in /sys/class/net)
```

## `A` section — every 3rd interval

Static (18 sources, `sources.go:53`):
```
ps auxwww
cat /proc/interrupts
cat /proc/softirqs
cat /proc/net/dev
cat /proc/net/softnet_stat
cat /proc/net/netstat
cat /proc/net/snmp
cat /proc/net/snmp6
cat /proc/net/sockstat
iptables -vnL
iptables -t nat -vnL
ip6tables -vnL
ip6tables -t nat -vnL
cat /proc/sys/net/netfilter/nf_conntrack_count
cat /proc/sys/net/netfilter/nf_conntrack_max
bridge fdb show
bridge vlan show
ip route show table all
```

Per-process I/O (`procio.go`), one synthetic sample built from `/proc/<pid>/io` of every process, no command run:
```
cat /proc/*/io             (table: pid rchar wchar syscr syscw read_bytes write_bytes
                            cancelled_write_bytes comm; only processes with non-zero
                            read_bytes or write_bytes)
```

ZFS, only while a pool has a directory under `/proc/spl/kstat/zfs` (`zfs.go`, pools re-discovered each A section):
```
cat /proc/spl/kstat/zfs/<pool>/txgs
zpool iostat -v -l -q -p
zpool iostat -w -p
zpool status -s -p
```
`zpool` is run directly, as `chroot /hostfs zpool` in the EVE-OS debug container, or as `eve exec pillar zpool`; the recorded `cmd` is always the plain one. Each command is killed after 10s, and after one has failed having run 3s or longer the rest are skipped for that A section.

SMART, per whole disk (`smart.go`; the `sd*` and `nvme*` entries of `/sys/block` that are not hidden, have a medium and are not iSCSI LUNs such as attached Longhorn volumes, re-discovered each A section):
```
smartctl -x /dev/<disk>
```
Executed as `smartctl -n standby -x /dev/<disk>` (a spun-down disk is not woken up), through `chroot /hostfs` when the binary is only in the host root; the recorded `cmd` is always the plain one. The exit status is a bit mask, so `err` (`exit status N`) is recorded **together with** the output instead of replacing it: only bits 0 and 1 mean there is no report. Each command is killed after 10s and given up on 2s later if it is still there (a `smartctl` waiting in the kernel on a dead disk cannot be killed); after a time-out the remaining disks are skipped for that A section, and the disk that timed out is not queried again for 10 minutes, nor while its command has not returned.

Per interface (re-discovered from `/sys/class/net` each A section):
```
ip -d -s addr show <intf>
ethtool -k <intf>          (offloads)
ethtool -l <intf>          (channels)
ethtool -c <intf>          (coalescing)
ethtool -g <intf>          (ring sizes)
ethtool -S <intf>          (driver stats)
ethtool --phy-statistics <intf>
tc -s qdisc show dev <intf>
tc -s class show dev <intf>
cat /sys/class/net/<intf>/statistics/*        (every file)
cat /sys/class/net/<intf>/queues/**           (every file, recursive — rx/tx per-queue)
```

Per namespace given with `-n` (all via `ip netns exec <ns> …`):
```
cat /proc/net/dev, softnet_stat, netstat, snmp, snmp6, sockstat, /proc/softirqs
iptables -vnL, iptables -t nat -vnL, ip6tables -vnL, ip6tables -t nat -vnL
```
plus the same 9 per-interface commands for each interface found inside the namespace.

With `-k3s` (13 sources, `k3s.go`, run last in the A section):
```
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl get daemonsets,deployments,replicasets -A -o wide
kubectl get pvc,pv,sc,volumeattachments -A -o wide
kubectl get events -A --field-selector type!=Normal --sort-by=.lastTimestamp
kubectl top node
kubectl top pod -A --sum
kubectl get --raw /readyz?verbose
kubectl get vmi,vmirs -A -o wide
kubectl -n longhorn-system get nodes.longhorn.io,volumes.longhorn.io,engines.longhorn.io,replicas.longhorn.io,instancemanagers.longhorn.io,settings.longhorn.io -o wide
kubectl -n longhorn-system get nodes.longhorn.io -o yaml
etcdctl endpoint status --cluster -w table
etcdctl endpoint health --cluster
```
The recorded `cmd` is as listed. What is executed is prefixed with whatever reaches the tool (`kubectl`, `k3s kubectl`, or `eve exec kube kubectl` in the EVE-OS debug container; same for `etcdctl`) and carries `--request-timeout=10s` (kubectl) or the k3s etcd client TLS flags (etcdctl). Each command is killed after 15s, and after one command has failed having run 5s or longer the rest are skipped for that A section (recorded with `err` `skipped: ...`).

## `B` section — every interval

Static (9 sources):
```
cat /proc/stat
cat /proc/meminfo
cat /proc/loadavg
cat /proc/net/softnet_stat
cat /proc/pressure/cpu
cat /proc/vmstat
cat /proc/pressure/memory
cat /proc/diskstats
cat /proc/pressure/io
```

ZFS kstats, only while a pool is imported (discovered each A section):
```
cat /proc/spl/kstat/zfs/{arcstats,zil,dmu_tx}
cat /proc/spl/kstat/zfs/<pool>/{state,iostats}
cat /proc/spl/kstat/zfs/<pool>/objset-*            (one per mounted dataset / zvol)
```

cgroups (discovered by tree walk each A section):
- v2: every `cpu.stat`, `memory.stat`, `memory.current`, `io.stat` under `/sys/fs/cgroup`
- v1: every `cpu.stat` under `/sys/fs/cgroup/cpu`, every `memory.stat` under `/sys/fs/cgroup/memory`

Per QEMU process (`/proc/*/comm` starting with `qemu-system`, which the kernel cuts to 15 chars, e.g. `qemu-system-x86`, or equal to `qemu-kvm`, which is what KubeVirt / EVE-K runs; found by one scan of `/proc` per A section):
```
cat /proc/<pid>/{stat,statm,status,wchan,sched,schedstat,io}
cat /proc/<pid>/task/<tid>/{stat,comm}     (every thread — vCPU threads, and on kernels
                                            from 6.4 the vhost-<pid> workers)
cat /proc/<kpid>/{stat,comm}               (kernel threads whose comm holds the QEMU pid as a
                                            complete number: vhost-<pid>, kvm-pit/<pid>; for
                                            kvm-pit the pid is the one inside QEMU's own PID
                                            namespace, e.g. kvm-pit/71 for a QEMU in a pod)
```

Per `-ping <IPv4>` target (continuous background ICMP echo, 10 requests/s, 500ms timeout — `ping.go`):
```
ping <ip>            (synthetic source, no external command: cumulative tx/tx_err/rx/rx_err/
                      lost/late/dup/stray counters, rtt sum and sum-of-squares in µs, plus
                      per-interval rtt min/max and in-flight count; "key value" lines like
                      /proc/vmstat — field reference in cmd/msu-collect/README.md)
```

## Three things worth knowing

**Startup latency is ~2 minutes.** Both fio benchmarks are in `init`, each `--runtime=60 --time_based`, and they run *before* the sampling loop. The `/persist/vault` one is guarded by a directory test, but the `$HOME` one is unconditional — so even on EVE-OS you pay 60s, and off EVE-OS you pay 60s plus an error-recording attempt on the vault script. Any capture is preceded by a minute of synchronous 4k random-write disk load, which will show up in the first samples' `diskstats`/`pressure/io` if the loop overlaps at all.

**Namespace sysfs is intentionally omitted.** Per-interface `statistics/` and `queues/` files are collected only in the root namespace; `sources.go:112` documents this as a deliberate gap versus the shell script, which used `ip netns exec … find`. So NS interface counters come only from `ethtool -S` and `/proc/net/dev`.

> TODO: Double-check the NS vs. interface counters statement, I think that sysfs files are present for all interfaces even those in non-default NSes.

**The Go collector is a superset of the shell script except for HZ/PSZ.** It adds `lscpu/lsmem/dmidecode/lspci`, fio, `task/*/comm`, and the vhost/kvm-pit kernel threads (the script only dumped `task/*/stat`). But `collectASection` refreshes `c.hz`/`c.psz` every A section into fields that are only ever emitted in the already-written header (`collector.go:154`) — those two `getconf` calls are dead work, and unlike the script you get no per-interval record of them. Harmless unless you ever expect HZ to change mid-capture.
