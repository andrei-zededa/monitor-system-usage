# msu-collect

System monitoring data collector for EVE-OS. Replaces `script/monitor_system_usage.sh`
with a Go binary that writes structured CBOR output instead of ad-hoc text.

Designed to run inside an EVE-OS debug container (`eve enter debug`) for extended
periods. Data is flushed to disk every `-flush-interval` collection intervals
(default 6, i.e. every 60s at the default 10s interval) so that a system crash
loses at most that much data; use `-flush-interval 1` to flush every interval.
Memory usage is bounded regardless of runtime duration.

## Usage

```
msu-collect [flags]
```

### Flags

| Flag | Default | Description |
|------|---------|-------------|
| `-interval` | `10` | Collection interval in seconds |
| `-flush-interval` | `6` | Flush to disk every N collection intervals (default: 6 = every 60s at 10s interval) |
| `-n` | (none) | Comma-separated list of network namespaces to also monitor |
| `-o` | stdout | Output file path (`.msu.cbor`). If omitted, writes to stdout |
| `-include-env` | `filtered` | Environment to record in header: `filtered` (drop secret-looking keys), `all`, or `none` |
| `-ping` | (none) | IPv4 address to ping continuously; repeatable (or comma-separated). Counters are recorded in every B section as `ping <ip>` |
| `-ping-interval` | `100ms` | Time between ICMP echo requests sent to each `-ping` target (10 requests/s by default) |
| `-ping-timeout` | `500ms` | Time to wait for an echo reply before counting the request as lost |
| `-max-size` | `0` (off) | Rotate the output file once it reaches this size (`200M`, `2G`, or plain bytes). Requires `-o`. See [Output Rotation](#output-rotation) |
| `-max-files` | `3` | Number of output files to keep when rotating, including the current one |
| `-k3s` | off | Also collect K3s / Kubernetes, etcd and Longhorn state in every A section by running `kubectl` and `etcdctl`. See [K3s / Longhorn](#k3s--longhorn-with--k3s) |
| `-dump` | (none) | Dump a CBOR file to human-readable text and exit |
| `-version` | | Print version and exit |

### Examples

```sh
# Collect to a file, 10s interval:
msu-collect -o /persist/newlog/keepSentQueue/msu_data.msu.cbor

# Collect with network namespace monitoring:
msu-collect -n ns1,ns2 -o /persist/msu.cbor

# Also monitor reachability and latency of the gateway and a remote host
# (10 ICMP echo requests/s each, counters in every B section):
msu-collect -ping 192.168.1.1 -ping 8.8.8.8 -o /persist/msu.cbor

# Bound disk use on a long capture: rotate at 200 MB and keep the 5 most
# recent files (msu.cbor, msu.cbor.1 ... msu.cbor.4, about 1 GB in total):
msu-collect -o /persist/msu.cbor -max-size 200M -max-files 5

# On a K3s node (e.g. EVE-K) also record cluster, etcd and Longhorn state
# in every A section:
msu-collect -k3s -o /persist/msu.cbor -max-size 200M

# Inspect a CBOR file:
msu-collect -dump /persist/msu.cbor | less

# Typical EVE-OS deployment:
eve enter debug
apk add --no-cache musl-utils iproute2 ethtool smartmontools
msu-collect -interval 10 -o /persist/newlog/keepSentQueue/msu.cbor &
```

## Output Format

CBOR (RFC 8949) sequence — concatenated self-contained CBOR items. The
file starts with a single header record, followed by a mix of source
definitions and samples. Every record carries a `type` field so readers
can dispatch between the three record kinds.

The `msu` analyzer (`cmd/msu`) auto-detects CBOR vs legacy text format
and can process both transparently.

**Format version 2** — not backwards-compatible with v1. Timestamps are
now int64 unix-nanoseconds; `section`/`cmd`/`ns` are deduplicated via a
small integer source dictionary; the header carries additional
invocation metadata.

### Header Record

Written once at the start of each output file (see
[Output Rotation](#output-rotation)). Contains system and invocation metadata:

| Field | Description |
|-------|-------------|
| `v` | Format version (currently 2) |
| `type` | Always `"header"` |
| `ts` | Start time (int64 unix-nanoseconds UTC) |
| `msu_ver` | Collector version |
| `hz` | `CLK_TCK` — kernel clock ticks per second |
| `psz` | `PAGESIZE` in bytes |
| `cgroup_v` | Cgroup version (1 or 2) |
| `hostname` | `/proc/sys/kernel/hostname` |
| `kern_ostype` | `/proc/sys/kernel/ostype` (e.g. `Linux`) |
| `kern_release` | `/proc/sys/kernel/osrelease` (e.g. `6.18.19`) |
| `kern_version` | `/proc/sys/kernel/version` (e.g. `#1 SMP ...`) |
| `interval_ns` | Sampling interval in nanoseconds |
| `flush_every_n` | Flush every N collection intervals |
| `cmdline` | `os.Args` of the msu-collect invocation |
| `env` | Environment map (possibly filtered — see `env_mode`) |
| `env_mode` | `"filtered"`, `"all"`, or `"none"` |
| `segment` | 0 for the first file of a run, incremented on every `-max-size` rotation (omitted when 0) |

**Env filtering**: by default (`-include-env=filtered`), keys matching
the case-insensitive regex
`(TOKEN|KEY|SECRET|PASSWORD|PASSWD|AUTH|CREDENTIAL|COOKIE)` are dropped
before the env map is written. Use `-include-env=none` to omit the env
entirely, or `-include-env=all` to capture every variable. Collected
files may still contain secrets from the output of monitored commands,
so treat them as sensitive regardless of env mode.

### Source Definition Record

Emitted inline the first time a given `(section, cmd, ns)` tuple is
used, just before the Sample that references it. Subsequent Samples
for the same tuple only carry the `src` ID.

| Field | Description |
|-------|-------------|
| `v` | Format version |
| `type` | Always `"src"` |
| `id` | uint16 source ID |
| `sec` | Section: `"init"`, `"A"`, or `"B"` |
| `cmd` | Canonical command identifier, e.g. `"cat /proc/stat"` |
| `ns` | Network namespace (omitted for root namespace) |

### Sample Record

One per collected file or command execution:

| Field | Description |
|-------|-------------|
| `v` | Format version |
| `type` | Always `"s"` |
| `ts` | Collection time (int64 unix-nanoseconds UTC) |
| `seq` | Monotonic interval counter |
| `src` | uint16 source ID — refers to a preceding SourceDef record |
| `out` | Raw output, newline-joined string |
| `err` | Error message if collection failed (omitted on success) |

## Collection Cadence

The collector runs in a loop with two section types, matching the original
shell script's behavior:

- **B sections** run every interval (default 10s) — lightweight, high-frequency data
- **A sections** run every 3rd interval (~30s) — heavier, less frequent data
- **Init** runs once before the loop — static system information
- **Ping monitors** (`-ping`) run continuously in background goroutines for the
  whole session, including init; their counters are snapshotted into every B section

Dynamic state (network interfaces, QEMU PIDs, cgroup paths) is re-discovered
at the start of each A section.

## Collected Data

### Init (one-time)

| Command | Purpose |
|---------|---------|
| `ethtool -i <intf>` | Driver info per network interface (driver name, version, bus info). Does not change at runtime. |
| `lsblk -a -o NAME,KNAME,MAJ:MIN,TYPE,SIZE,ROTA,FSTYPE,MOUNTPOINT` | Block device topology: what the device names in `/proc/diskstats` are (disk, partition, zvol, loop, device-mapper), their size, and what is mounted where. |

### A Section (every 3rd interval)

#### Process Listing

| Command | Purpose |
|---------|---------|
| `ps auxwww` | Full process listing with CPU%, MEM%, command lines. Provides general system overview and is used to identify QEMU processes and associated kernel threads. |

#### CPU / Interrupt Accounting

| Source | Purpose |
|--------|---------|
| `/proc/interrupts` | Per-CPU hardware interrupt counters by IRQ number. Shows interrupt distribution across CPUs. |
| `/proc/softirqs` | Per-CPU software interrupt counters by type (NET_RX, NET_TX, TIMER, SCHED, etc.). Key for diagnosing network processing bottlenecks. |

#### Network Stack

| Source | Purpose |
|--------|---------|
| `/proc/net/dev` | Per-interface packet/byte counters and error counts (RX/TX). |
| `/proc/net/softnet_stat` | Per-CPU packet processing counters: packets processed, drops, time_squeeze events. Hex-encoded, one row per CPU. Drops or squeezes indicate the CPU can't keep up with packet rate. |
| `/proc/net/netstat` | Extended TCP statistics (retransmits, SACKs, DSACK, fast retrans, etc.) and IP extension stats. |
| `/proc/net/snmp` | SNMP MIB counters: IP, ICMP, TCP, UDP aggregate statistics. |
| `/proc/net/snmp6` | IPv6 SNMP MIB counters. |
| `/proc/net/sockstat` | Socket usage summary: count of TCP, UDP, RAW sockets and memory usage. |

#### Firewall / Routing / Bridging

| Command | Purpose |
|---------|---------|
| `iptables -vnL` | IPv4 filter table rules with packet/byte counters. |
| `iptables -t nat -vnL` | IPv4 NAT table rules with counters. |
| `ip6tables -vnL` | IPv6 filter table rules with counters. |
| `ip6tables -t nat -vnL` | IPv6 NAT table rules with counters. |
| `bridge fdb show` | Bridge forwarding database (MAC address table). |
| `bridge vlan show` | VLAN configuration on bridge ports. |
| `ip route show table all` | All routing tables (main, local, custom). |

#### Connection Tracking

| Source | Purpose |
|--------|---------|
| `/proc/sys/net/netfilter/nf_conntrack_count` | Current number of tracked connections. |
| `/proc/sys/net/netfilter/nf_conntrack_max` | Maximum conntrack table size. Approaching the max causes packet drops. |

#### Per-Process I/O

| Source | Purpose |
|--------|---------|
| `cat /proc/*/io` | One table with the I/O counters of every process that has read from or written to storage: the raw material of an `iotop`-style view. |

This is a synthetic source like `ping <ip>`: no command is run, the collector
reads `/proc/<pid>/io` of every process and writes one sample. (One source per
PID would add an entry to the source dictionary for every process that ever
existed.) The output is a header line followed by one line per process, sorted
by PID:

```
pid rchar wchar syscr syscw read_bytes write_bytes cancelled_write_bytes comm
2644 1659530907 4550108946 442112 239022 1333129216 4496330752 36974592 containerd-shim
6836 9937035757 12408339233 1071541 541696 79941632 7567727810 1630208 containerd
```

The counters are cumulative since the process started, so the I/O done in an
interval is the difference between two samples. `read_bytes` / `write_bytes`
are what the process caused to be fetched from, or sent to, the storage layer;
`rchar` / `wchar` are what it passed through read and write system calls,
which includes pipes, sockets and `/proc`. `comm` is last because it can
contain spaces. Processes whose `read_bytes` and `write_bytes` are both zero
are left out; kernel threads are listed when they qualify.

The per-device side of the same picture, what `iostat` shows, is
`/proc/diskstats` in the B section.

On a 3-node EVE-K cluster about 100 of 390 processes per node qualified, and
building the table took 8 to 10 ms per A section.

#### ZFS (when a pool is imported)

Collected only while at least one pool has a directory under
`/proc/spl/kstat/zfs/`; a loaded zfs module without a pool collects nothing.
The pools are re-discovered in every A section.

| Source | Purpose |
|--------|---------|
| `/proc/spl/kstat/zfs/<pool>/txgs` | One line per recent transaction group: bytes dirtied, read and written, and the time spent open, quiescing, waiting and syncing. The most direct view of how long ZFS takes to get data to disk. Covers the last `zfs_txg_history` groups, so nothing is lost at the A cadence. |
| `zpool iostat -v -l -q -p` | Per vdev: operations and bandwidth, average latencies split into disk and queue wait (`-l`), and the current depth of every I/O queue (`-q`). Throughput and latency are averages since the pool was imported; the queue depths are instantaneous. |
| `zpool iostat -w -p` | Latency histograms per pool. These are cumulative counts, so the difference between two samples is the latency distribution of the time in between. |
| `zpool status -s -p` | Pool and vdev health, read / write / checksum error counts, slow I/Os per vdev (`-s`), scrub and resilver progress. |

The recorded `cmd` is the plain `zpool ...` command. It is run as `zpool ...`
when the binary is in `PATH`, as `chroot /hostfs zpool ...` in the EVE-OS debug
container (which has no ZFS tools of its own but has the host's root file
system mounted at `/hostfs`), and as `eve exec pillar zpool ...` if only the
`eve` helper is available. Each command is killed after 10 seconds, and once
one has failed after running 3 seconds or longer the remaining ones are
skipped for that A section, as for the `-k3s` commands.

The cheap, frequently changing ZFS counters are read in the B section, see
[ZFS Kernel Statistics](#zfs-kernel-statistics).

Measured on EVE-K nodes with one mirrored pool: the A-section ZFS sources took
25 to 29 ms and 21 kB per pass (`txgs` is 14 kB of that, the three `zpool`
commands 8 to 19 ms each), the B-section kstat files about 1 ms and 14 kB per
pass.

#### Disk Health (SMART)

Collected for every whole disk that `smartctl` can talk to: the `sd*` (SATA,
SAS, USB) and `nvme*` entries of `/sys/block/`, under the names that
`/proc/diskstats` and `lsblk` use. Devices without a medium (size 0) and the
hidden per-path devices of a multipath NVMe namespace are left out. So are
iSCSI LUNs: they are volumes served over the network and not disks of the
machine, and on an EVE-K node every attached Longhorn volume is one. Loop,
device-mapper, md, zvol, eMMC and virtio devices have no SMART data. The disks
are re-discovered in every A section.

| Source | Purpose |
|--------|---------|
| `smartctl -x /dev/<disk>` | Everything the device reports about itself: model, serial number and firmware, the health verdict, the attributes or the NVMe health log (wear, spare capacity, reallocated and pending sectors, media errors, temperature, power-on hours, power cycles, unsafe shutdowns, amount of data written), the error log and the self-test log. For ATA disks also the device statistics and the SATA link error counters (CRC errors point at cabling), for SAS disks the error counter logs and the phy events. |

The recorded `cmd` is the plain `smartctl -x /dev/<disk>`. It is run with
`-n standby` in front of `-x`, so that a disk which is spun down is reported as
such instead of being woken up every A section, and as `chroot /hostfs
smartctl ...` when the binary is not in `PATH` but in the host's root file
system. `smartctl` needs root. When it is not installed every sample records
that; the collector's best-effort `apk add` at startup includes
`smartmontools`.

**A sample with an error usually still has the report.** The exit status of
`smartctl` is a bit mask, recorded as `exit status N` in `err`, and the
output is kept next to it:

| Bit | Value | Meaning | Report in `out` |
|-----|-------|---------|-----------------|
| 0 | 1 | Command line did not parse. | no |
| 1 | 2 | Device could not be opened or identified, or is spun down. | no, only the reason |
| 2 | 4 | A command to the disk failed, or a checksum error in the data. | yes, possibly incomplete |
| 3 | 8 | The health check returned "DISK FAILING". | yes |
| 4 | 16 | Prefail attributes at or below their threshold. | yes |
| 5 | 32 | Attributes were at or below their threshold in the past. | yes |
| 6 | 64 | The error log has entries. | yes |
| 7 | 128 | The self-test log has errors. | yes |

SMART data is wanted most when a disk is failing, which is also when the disk
stops answering, and a `smartctl` waiting in the kernel for its command to
complete cannot be killed. So that such a disk does not stall the collection
loop over and over:

- Each command is killed after 10 seconds. If it is still there 2 seconds
  later the collector stops waiting for it and records
  `timed out after 10s and still running 2s after it was killed`.
- Once a command has timed out the remaining disks are not queried in that A
  section (`err` is `skipped: "smartctl -x /dev/<disk>" timed out`), so an A
  section never waits for more than one time limit. They are queried in the
  next one.
- A disk whose command timed out is left alone for 10 minutes, and for as long
  as that command has not returned (`err` starts with `skipped:`).

The I/O counters of the same devices are `/proc/diskstats` in the B section.

#### Per-Interface Details (for each interface in `/sys/class/net/`)

| Command | Purpose |
|---------|---------|
| `ip -d -s addr show <intf>` | Interface addresses, flags, and detailed packet statistics. |
| `ethtool -k <intf>` | Offload features (TSO, GSO, GRO, checksum offload, etc.). |
| `ethtool -l <intf>` | Number of RX/TX queues (channels). |
| `ethtool -c <intf>` | Interrupt coalescing settings (rx-usecs, tx-usecs, etc.). |
| `ethtool -g <intf>` | Ring buffer sizes (RX/TX ring depths). |
| `ethtool -S <intf>` | Driver-specific NIC statistics (detailed per-queue counters). |
| `ethtool --phy-statistics <intf>` | PHY-level statistics. |
| `tc -s qdisc show dev <intf>` | Traffic control queueing discipline stats (drops, backlog, etc.). |
| `tc -s class show dev <intf>` | Traffic control class stats. |
| `/sys/class/net/<intf>/statistics/*` | Kernel interface counters (rx_bytes, tx_packets, rx_dropped, etc.). |
| `/sys/class/net/<intf>/queues/**/*` | Per-queue settings (tx_timeout, rps_cpus, rps_flow_cnt, etc.). |

#### Network Namespace Data (for each namespace specified via `-n`)

All of the following are collected inside each namespace via `ip netns exec`:

- `/proc/net/dev`, `softnet_stat`, `netstat`, `snmp`, `snmp6`, `sockstat`
- `/proc/softirqs`
- `iptables -vnL`, `iptables -t nat -vnL`, `ip6tables -vnL`, `ip6tables -t nat -vnL`
- Per-interface: `ip addr show`, `ethtool -k/-l/-c/-g/-S/--phy-statistics`, `tc qdisc/class`

#### K3s / Longhorn (with `-k3s`)

Collected at the end of every A section, only when `-k3s` is given. The `cmd`
of each sample is the plain command shown below, whatever is needed to reach
the tool on the node (see [How the tools are run](#how-the-tools-are-run)).

| Command | Purpose |
|---------|---------|
| `kubectl get nodes -o wide` | Node readiness, roles, versions, internal IPs. |
| `kubectl get pods -A -o wide` | Every pod with status, restart count, age and node. |
| `kubectl get daemonsets,deployments,replicasets -A -o wide` | Desired vs. ready counts of the controllers. EVE-K's own readiness checks compare these for Longhorn and KubeVirt. |
| `kubectl get pvc,pv,sc,volumeattachments -A -o wide` | Storage objects: claims and their binding, volumes, storage classes, and which volume is attached to which node. |
| `kubectl get events -A --field-selector type!=Normal --sort-by=.lastTimestamp` | Warning events (failed scheduling, failed attach/mount, back-off, ...). `Normal` events are left out, see below. |
| `kubectl top node` | CPU and memory usage per node from the metrics API. |
| `kubectl top pod -A --sum` | CPU and memory usage per pod, with totals. |
| `kubectl get --raw /readyz?verbose` | API server readiness checks, including its view of etcd. |
| `kubectl get vmi,vmirs -A -o wide` | KubeVirt VM instances (phase, node, ready) and their replica sets. |
| `kubectl -n longhorn-system get nodes.longhorn.io,volumes.longhorn.io,engines.longhorn.io,replicas.longhorn.io,instancemanagers.longhorn.io,settings.longhorn.io -o wide` | Longhorn state: node ready/schedulable, volume state and robustness, engine and replica state and placement, instance managers, and every Longhorn setting. |
| `kubectl -n longhorn-system get nodes.longhorn.io -o yaml` | Per-disk `storageAvailable` / `storageScheduled` / `storageReserved` / `storageMaximum` and the disk scheduling conditions, which the table form does not show. This is what tells why Longhorn refuses to place a replica. |
| `etcdctl endpoint status --cluster -w table` | Embedded etcd: DB size, leader, raft term and index per member. |
| `etcdctl endpoint health --cluster` | Embedded etcd: health and round-trip time of a quorum read per member. |

Resource types are grouped into one `kubectl` invocation per component on
purpose: what costs is starting `kubectl`, not what one invocation asks for.
A multi-type `get` fails as a whole when the API server does not know one of
the types, so a cluster without KubeVirt or without Longhorn records an error
for that one sample and still collects the rest.

`Normal` events are excluded because the API server keeps events around and
the complete list is read again on every pass: on a small, healthy EVE-K
cluster that list was about 1100 lines (240 KB), against about 80 lines for
the non-`Normal` events.

##### How the tools are run

| Environment | `kubectl` is run as | `etcdctl` is run as |
|-------------|--------------------|---------------------|
| `kubectl` / `etcdctl` in `PATH` | `kubectl ...` | `etcdctl ...` |
| only `k3s` in `PATH` | `k3s kubectl ...` | `etcdctl ...` (fails, recorded as an error) |
| EVE-OS debug container (`eve` in `PATH`) | `eve exec kube kubectl ...` | `eve exec kube etcdctl ...` |

`kubectl` gets `--request-timeout=10s`. `etcdctl` gets the client certificate
of the embedded etcd from `/var/lib/rancher/k3s/server/tls/etcd/`, so it needs
a K3s server node and root.

##### When the API server does not answer

These are the only A-section commands that talk to a network service, and the
collection loop runs its sources one after the other. To keep a hung API
server from stalling everything else:

- every command is killed after 15 seconds;
- once a command has failed after running for 5 seconds or longer, the
  remaining `-k3s` commands of that A section are not run. They are written
  with an `err` of the form `skipped: "<cmd>" failed after <duration>`, so
  the gap is visible in the capture.

A command that fails quickly (unknown resource type, connection refused,
`kubectl` not installed) does not stop the ones after it. Its `err` holds the
exit status followed by the last line the command wrote to stderr.

##### Cost

Measured on a 3-node EVE-K 17.0.0-lts cluster (6 vCPUs and 16 GB per node,
default 10 s interval) against the same nodes without `-k3s`:

- An A section takes 3.3 to 3.7 s longer and uses 3.3 to 3.7 more CPU-seconds.
  That brings msu-collect from 1.2-2.8% to 11-12% of one CPU core. Nearly all
  of it is the start-up of `kubectl`, about 0.3 CPU-seconds per invocation.
- Every `kubectl` invocation peaks at about 145 MB of RSS for the roughly
  0.3 s it runs, one at a time. msu-collect's own memory does not change.
- About 85 kB is added to the output per A section.
- The collection loop sleeps a full interval after every pass, so A sections
  end up about 34 s apart instead of about 31 s.
- On EVE-OS `eve exec` moves the command it runs to the root cgroups, so
  `kubectl` and `etcdctl` are not held to the debug container's CPU set or
  memory limit.

### B Section (every interval)

#### CPU

| Source | Purpose |
|--------|---------|
| `/proc/stat` | Aggregate and per-CPU time counters (user, nice, system, idle, iowait, irq, softirq, steal, guest). The primary source for CPU utilization calculation. Also contains total softirq counts, context switches, process creation rate. |
| `/proc/loadavg` | 1/5/15 minute load averages and running/total process counts. |
| `/proc/pressure/cpu` | PSI (Pressure Stall Information) for CPU — avg10, avg60, avg300 stall percentages. |
| `/proc/net/softnet_stat` | Also collected in B section for higher-frequency packet processing monitoring. |

#### Memory

| Source | Purpose |
|--------|---------|
| `/proc/meminfo` | Detailed memory breakdown: MemTotal, MemFree, MemAvailable, Buffers, Cached, SwapTotal, SwapFree, AnonPages, Mapped, Slab, PageTables, HugePages, etc. |
| `/proc/vmstat` | Virtual memory statistics: page faults, page-in/out, swap-in/out, OOM kills, compaction, etc. |
| `/proc/pressure/memory` | PSI for memory stalls. |

#### Disk I/O

| Source | Purpose |
|--------|---------|
| `/proc/diskstats` | Per-block-device I/O statistics: reads/writes completed, sectors transferred, time spent in I/O, in-flight requests. |
| `/proc/pressure/io` | PSI for I/O stalls. |

#### ZFS Kernel Statistics

Read only while a pool is imported (see [ZFS](#zfs-when-a-pool-is-imported)).

| Source | Purpose |
|--------|---------|
| `/proc/spl/kstat/zfs/arcstats` | Size and target of the ARC, hits and misses, memory throttling. The ZFS counterpart of `/proc/meminfo`: the ARC is not page cache and does not show up there as such. |
| `/proc/spl/kstat/zfs/zil` | Intent log activity: the synchronous writes (`fsync`, `O_SYNC`) of everything stored in the pool. |
| `/proc/spl/kstat/zfs/dmu_tx` | Transaction assignment, with the counters that tell when and why writers were delayed or throttled. |
| `/proc/spl/kstat/zfs/<pool>/state` | Pool state (`ONLINE`, `DEGRADED`, `SUSPENDED`, ...). |
| `/proc/spl/kstat/zfs/<pool>/iostats` | Pool-level I/O counters. |
| `/proc/spl/kstat/zfs/<pool>/objset-*` | One file per mounted dataset or zvol, with its name and its read / write operation and byte counters. Differencing them gives a "top by dataset": which file system or zvol the I/O belongs to. |

#### Cgroup Statistics

Automatically discovered via filesystem walk. Supports both cgroup v1 and v2.

**Cgroup v1:**

| Source | Purpose |
|--------|---------|
| `/sys/fs/cgroup/cpu/**/cpu.stat` | Per-cgroup CPU throttling: nr_periods, nr_throttled, throttled_time. |
| `/sys/fs/cgroup/memory/**/memory.stat` | Per-cgroup memory counters: cache, rss, mapped_file, pgfault, etc. |

**Cgroup v2:**

| Source | Purpose |
|--------|---------|
| `/sys/fs/cgroup/**/cpu.stat` | CPU usage and throttling per cgroup. |
| `/sys/fs/cgroup/**/memory.stat` | Memory usage breakdown per cgroup. |
| `/sys/fs/cgroup/**/memory.current` | Current memory usage of the cgroup in bytes. |
| `/sys/fs/cgroup/**/io.stat` | Per-device I/O statistics for the cgroup. |

#### QEMU Process Monitoring

For each running QEMU process three levels of thread data are collected. QEMU
processes are discovered by their `comm`, the kernel's 15-character task name:

| `comm` | Where |
|--------|-------|
| `qemu-system-x86`, `qemu-system-aar`, ... | `qemu-system-<arch>`, cut to 15 characters (an exact name match would miss it). EVE-OS with the KVM hypervisor runs `/usr/lib/xen/bin/qemu-system-x86_64`. |
| `qemu-kvm` | The name of the same binary on RHEL-family systems. KubeVirt's virt-launcher, and therefore EVE-K, runs `/usr/libexec/qemu-kvm`. |
| `.qemu-system-x8` | `qemu-system-<arch>` behind a NixOS wrapper. |

The process list is scanned once per A section; QEMU processes started in
between are picked up at the next one.

**1. QEMU process itself** (`/proc/<pid>/`):

| Source | Purpose |
|--------|---------|
| `/proc/<pid>/stat` | Process state, cumulative CPU time (utime + stime in clock ticks), priority, nice, num_threads, vsize, rss. Clock-tick precision (~10ms at HZ=100). |
| `/proc/<pid>/statm` | Memory usage in pages: total, resident, shared, text, data. |
| `/proc/<pid>/status` | Human-readable process status: UID, VmPeak, VmRSS, Threads, voluntary/involuntary context switches. |
| `/proc/<pid>/wchan` | Kernel function the process is currently blocked in (if sleeping). |
| `/proc/<pid>/sched` | Scheduler statistics: nr_switches, nr_voluntary_switches, exec_runtime, wait_sum, etc. |
| `/proc/<pid>/schedstat` | Raw scheduler accounting: time on CPU, time waiting on runqueue, number of timeslices. |
| `/proc/<pid>/io` | Bytes read and written by the VM's process: the disk I/O of the VM as the host sees it. |

**2. In-process threads** (`/proc/<pid>/task/<tid>/`):

These are threads within the QEMU process itself, including vCPU threads
(typically named `CPU 0/KVM`, `CPU 1/KVM`, etc.), I/O threads, and the main
QEMU thread. On recent kernels (6.4 and later) the vhost workers are here too,
as threads named `vhost-<pid>`, and so is `kvm-nx-lpage-re`.

| Source | Purpose |
|--------|---------|
| `/proc/<pid>/task/<tid>/stat` | Per-thread CPU time (utime + stime). Allows precise per-vCPU CPU usage calculation. |
| `/proc/<pid>/task/<tid>/comm` | Thread name (e.g. `CPU 0/KVM`, `worker`, `SPICE main loo`). Identifies what each thread does. |

**3. Associated kernel threads** (separate PIDs):

The kernel creates helper threads for QEMU VMs that run as separate processes,
not inside QEMU's task directory. They are found by name: a kernel thread
belongs to a QEMU process when its name contains that process' PID as a
complete number (`vhost-5756` belongs to PID 5756, not to PID 575).

Examples: `vhost-5756` (virtio host networking, on kernels before 6.4),
`kvm-pit/5756` (KVM PIT timer emulation).

Which PID that is depends on the thread. `kvm-pit` is named after the PID the
QEMU process has in its own PID namespace; the others carry the PID seen from
the host. On EVE-OS with the KVM hypervisor QEMU runs in the host PID
namespace and the two are the same. On EVE-K QEMU runs inside a pod: host PID
3752 is PID 71 in there, and its thread is `kvm-pit/71`. The collector reads
the namespaced PID from the `NSpid` line of `/proc/<pid>/status` and looks for
it in `kvm-pit` names only, since a small number like 71 also appears in
unrelated names such as `kworker/71:0`. When the QEMU processes of several
pods have the same PID inside their pods, each `kvm-pit` thread is given to
the QEMU process that was started last before the thread was.

| Source | Purpose |
|--------|---------|
| `/proc/<kthread_pid>/stat` | CPU time for the kernel thread. `vhost-*` threads often consume significant CPU for network-heavy VMs. |
| `/proc/<kthread_pid>/comm` | Kernel thread name. |

This three-level collection provides complete CPU accounting for virtual machines:
the analyzer can compute per-vCPU usage, vhost overhead, and total VM cost by
summing the appropriate thread times from `/proc/*/stat` (fields 14+15: utime+stime),
which are in clock ticks — far more precise than the seconds-resolution TIME column
from `ps`.

#### ICMP Echo (Ping) Monitors

For each `-ping <IPv4>` target a background goroutine sends one ICMP echo
request every `-ping-interval` (default 100ms, i.e. 10 requests/s) and waits
up to `-ping-timeout` (default 500ms) for the reply. The monitors run for the
whole session, including the init phase, and their counters are snapshotted
into every B section as a sample whose `cmd` is `ping <ip>`. The output is
one `key value` pair per line, like `/proc/vmstat`:

```
target 10.0.0.1
mode raw
id 5662
interval_us 100000
timeout_us 500000
tx 61
tx_err 0
rx 61
rx_err 0
lost 0
late 0
dup 0
stray 0
pending 0
rtt_sum_us 5927
rtt_sumsq_us 721227
rtt_last_us 89
rtt_min_us 32
rtt_max_us 161
```

| Field | Meaning |
|-------|---------|
| `mode` | `raw` (SOCK_RAW ICMP socket, needs `CAP_NET_RAW`), `dgram` (unprivileged `IPPROTO_ICMP` datagram socket, needs the process gid inside `net.ipv4.ping_group_range`), or `none` while no socket could be opened — then the sample's `err` carries the reason and the monitor retries every 5s. |
| `id` | ICMP echo identifier used by this monitor (distinct per target). |
| `interval_us`, `timeout_us` | Effective `-ping-interval` / `-ping-timeout`. |
| `tx` | Echo requests handed to the kernel. |
| `tx_err` | Send attempts that failed (e.g. `network is unreachable`). The most recent error text since the previous sample is recorded in the sample's `err` field. |
| `rx` | Replies received within the timeout. |
| `rx_err` | Socket read errors. |
| `lost` | Requests with no reply within the timeout. |
| `late` | Replies that arrived after the timeout. Each one was already counted in `lost`. |
| `dup` | Additional replies for an already answered request. |
| `stray` | Replies carrying our identifier that match no outstanding request, or that came from a different source address. |
| `pending` | Requests still waiting for a reply at sample time (instantaneous, not cumulative). |
| `rtt_sum_us`, `rtt_sumsq_us` | Sum and sum of squares of in-time reply RTTs, in microseconds. Late replies are excluded. |
| `rtt_last_us` | RTT of the most recent in-time reply. |
| `rtt_min_us`, `rtt_max_us` | Smallest / largest RTT **since the previous sample**; `0` when no reply arrived in that interval. |

Everything except `pending`, `rtt_last_us`, `rtt_min_us` and `rtt_max_us` is
cumulative since the monitor started, so per-interval figures come from
differencing consecutive samples, exactly like `/proc` counters:

- requests sent in the interval: `Δtx`
- requests lost in the interval: `Δlost` (or `Δlost − Δlate` to ignore replies that merely came late)
- packet loss %: `Δlost / Δtx × 100`
- mean RTT: `Δrtt_sum_us / Δrx`
- RTT standard deviation: `sqrt(Δrtt_sumsq_us / Δrx − mean²)`

A request is only known to be lost once its timeout expires, so a request sent
at the very end of an interval is counted as lost in the next one.

The `msu` analyzer can track any of these fields directly:

```sh
msu -ping msu.cbor                   # per-target summary, lossy intervals, episodes
msu -ping -ping-intervals msu.cbor   # every interval of every target
msu -command "ping 10.0.0.1" -field-pattern '^lost ' -section-type B msu.cbor
```

Privileges: the monitor first opens a raw ICMP socket (`CAP_NET_RAW`, always
available as root in the EVE-OS debug container) and falls back to an
unprivileged ICMP datagram socket. In raw mode the kernel is asked via
`ICMP_FILTER` to deliver only echo replies, and replies are matched on
identifier, source address and sequence number. No external `ping` binary is
used.

## Output Rotation

By default the output file grows for as long as the collector runs. With
`-max-size` it is rotated logrotate-style instead, so disk use stays bounded
at roughly `max-files x max-size`:

```
msu.cbor      current file
msu.cbor.1    previous file
msu.cbor.2    the one before that (dropped on the next rotation with -max-files 3)
```

The size is checked at every A-section boundary (every 3rd interval) and
once at startup, so a file can overshoot `-max-size` by up to three intervals
of data. If the file already exceeds the limit when the collector starts (a
restart on top of an earlier capture), it is rotated immediately.

Each file is self-contained and can be dumped or analyzed on its own. It
starts with its own header (`segment` incremented), followed by a replay of
the init-section samples with their original outputs and timestamps (the
commands, including the 60-second fio benchmarks, are not re-run), then a
full A section. Pick `-max-size` well above the size of the init section
(typically a few hundred KB), otherwise every file consists mostly of the
replay.

To analyze a longer window, concatenate the files oldest first. The reader
treats each additional header as another segment of the same run, and the
`msu` ping report does not count segments as new runs:

```sh
cat msu.cbor.2 msu.cbor.1 msu.cbor > all.msu.cbor
msu-collect -dump all.msu.cbor | grep '==== segment'
```

`-max-files 1` keeps only the current file: it is discarded and restarted
whenever it reaches the limit. Files numbered `-max-files` or higher that
were left behind by an earlier run with a larger `-max-files` are not
removed. Rotation requires `-o`; stdout cannot be rotated.

## Crash Safety

Data is flushed to disk (`bufio.Flush()` + `fsync()`) every `-flush-interval`
collection intervals (default 6, i.e. every 60s at a 10s collection interval).
On crash, at most that many intervals of data are lost. Use `-flush-interval 1`
for maximum safety (flush every collection interval) at the cost of more disk
I/O. CBOR's self-describing framing means a truncated last record is detectable
and all prior records remain valid. A rotation flushes and fsyncs the old file
before renaming it and flushes the new file's header and init replay right
away, so neither side is left half-written.

## Memory Usage

Each sample is CBOR-encoded directly to a 64KB buffered writer and not retained
in memory. The buffer is flushed every `-flush-interval` intervals. Memory
usage stays bounded at ~1-2MB regardless of how long the collector runs. With
`-max-size` rotation enabled, the init-section outputs (`lscpu`, `dmidecode`,
`lspci -vv`, fio, ...) are additionally retained, typically a few hundred KB,
so they can be replayed into each new file.
