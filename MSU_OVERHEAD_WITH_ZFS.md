All four items are done: the QEMU match is fixed, the ZFS and disk I/O collectors are in and on by default, the cluster is rebuilt with a ZFS-mirrored persist and both apps online, and the third evaluation shows the new collectors cost about 0.12–0.14% of one core. msu-collect as a whole is at 1.3–2.5% of a core per node, the same as before `-k3s`.

## a) QEMU match

- **Cause:** on EVE-K the VM process is `qemu-kvm` inside a pod, so the `qemu-system` name match never found it.
- **Fix:** `qemu-kvm` is now recognised alongside `qemu-system-*`, and the per-VM kernel thread `kvm-pit` is matched through the PID the process has inside its pod (`kvm-pit/73` belongs to host PID 6938). PIDs are matched as whole numbers, so `vhost-5756` no longer also matches PID 575.
- **EVE-KVM:** there QEMU runs in the host PID namespace, where the two PIDs are the same, so the old behaviour is unchanged.
- **Verified:**
  - live on EVE-K, where both VMs on node 1 are found with all threads and the right `kvm-pit`;
  - live on the hypervisor, which runs `qemu-system-x86_64` in the host namespace the way EVE-KVM does;
  - unit tests modelled on both layouts.
- **Not verified:** I had no real EVE-KVM node to run it on.
- **Also changed:** the analyzer's `ps`-based QEMU chart recognises `qemu-kvm` too, and the NixOS-wrapped name (`.qemu-system-x8`) is matched, which the old code missed on your hypervisor.

## b) ZFS and disk I/O collectors

All are on by default; the ZFS ones only run while a pool is imported.

| Section | Source                                                                           | What it gives                                                                |
| ------- | -------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| init    | `lsblk -a -o …`                                                                  | which device in `diskstats` is what                                          |
| A       | `cat /proc/*/io`                                                                 | one table of per-process I/O counters, the `iotop` equivalent                |
| A       | `zpool iostat -v -l -q -p`                                                       | per-vdev throughput, latency split, queue depths                             |
| A       | `zpool iostat -w -p`                                                             | cumulative latency histograms                                                |
| A       | `zpool status -s -p`                                                             | health, error and slow-I/O counts                                            |
| A       | `<pool>/txgs`                                                                    | per-transaction-group sync times                                             |
| B       | `arcstats`, `zil`, `dmu_tx`, `<pool>/state`, `<pool>/iostats`, `<pool>/objset-*` | ARC, sync writes, throttling, and I/O per dataset or zvol ("top by dataset") |
| B       | `/proc/<qemu>/io`                                                                | disk I/O per VM                                                              |

- **Already covered:** `/proc/diskstats` (what `iostat` reads) and I/O pressure were collected before.
- **Not added:** the `iotop` and `sysstat` binaries (not available in the debug container; the raw counters are collected instead), and cgroup-v1 `blkio` (it reads zero for buffered writes on these nodes).
- **Example of what the table shows:** over the 40-minute run on node 1 the top writers were a process named `exe` (320 MB), the two `zvol_tq` kernel threads (148 and 139 MB), and msu-collect itself (32 MB).

## c) Cluster

- **Layout:** each node now has a 29 GB qcow2 boot disk and two reserved 500 GB devices, one per host NVMe, as the ZFS mirror for `/persist`.
- **Config change:** `edge_nodes.tf` only: reservations, disks, and the installer options `eve_install_disk=vda eve_persist_disk=vdb,vdc eve_install_zfs_with_raid_level=raid1`.
- **Third disk:** zedamigo's `disk` block takes at most two disks, so the second mirror half is passed through `extra_qemu_args`.
- **Result:** destroyed and re-applied, 53 resources added. `zpool status` shows `mirror-0` of `vdb` and `vdc` ONLINE on each node, and both apps are `ONLINE`.

## d) Evaluation on the ZFS cluster (no `-k3s`, new collectors on)

|                                           | Node 1                 | Node 2                 | Node 3                 |
| ----------------------------------------- | ---------------------- | ---------------------- | ---------------------- |
| Interfaces / memory cgroups / VMs         | 30 / 69 / 2            | 49 / 135 / 0           | 24 / 60 / 0            |
| **CPU**, share of one core                | 1.5%                   | 2.5%                   | 1.3%                   |
| of which the new collectors               | 0.14%                  | 0.14%                  | 0.12%                  |
| New collectors per A pass / per B pass    | 33 ms / 3.4 ms         | 39 ms / 1.3 ms         | 33 ms / 1.0 ms         |
| Node-wide busy cores, running vs stopped  | +0.025                 | +0.020                 | +0.020                 |
| **Memory**, msu-collect RSS (max)         | 11.8 MB                | 12.3 MB                | 10.3 MB                |
| Peak for the whole process tree           | 18.5 MB                | 20.3 MB                | 17.6 MB                |
| **Disk**, output written                  | 19.9 kB/s (1.7 GB/day) | 26.3 kB/s (2.3 GB/day) | 16.1 kB/s (1.4 GB/day) |
| of which the new collectors               | 3.5 kB/s               | 2.2 kB/s               | 2.2 kB/s               |
| Extra physical writes, both mirror halves | +18 kB/s               | +46 kB/s               | +3 kB/s                |

- **CPU:**
  - The base cost per interface is unchanged from the first run, about 15 ms per interface per A pass. The cluster came up with pods placed differently, so node totals don't line up one-to-one with run 1.
  - The new-collector figures are wall time between samples, which for these sources is close to CPU time.
- **Memory:** no change; `zpool` peaks at 3.6 MB.
- **Disk:**
  - The output is raw volume. ZFS compresses it: node 1's 32.8 MB capture occupies 9.1 MB.
  - The extra physical writes are within noise on a 1.3 MB/s idle baseline. That baseline is itself about six times what the ext4 nodes wrote.
  - Write IOPS rose by about 1.5 on 95.
- **New sources:** 1,454–1,509 ZFS and per-process I/O samples per node, none failed.
- **Startup on ZFS:**
  - The init section still takes 122 s and 46–52 CPU-seconds.
  - Its `fio` run on `/persist/vault` now manages only about 115 MB in 60 s, against 670–790 MB on ext4, and causes about 3 GB of physical writes per node.

## State

- **Uploads to the target became very slow mid-session** (under 5 kB/s through the jump host; downloads were fine). I worked around it by sending a 54 KB source tarball and building the binaries on the target, which has Go.
- **Nodes** run the new build without `-k3s`, capturing to `/persist/msu-collect/msu.cbor`.
- **Captures** from the old cluster and node 1's run-3 capture are in `~/msu_captures`.
- **Repo:**
  - I left your staged changes alone; this round is unstaged on top of it.
  - New files are `zfs.go`, `procio.go` and their tests; `discover.go` is rewritten; the docs are updated.
  - I did not touch the `MSU_OVERHEAD*.md` files this time.
- **Results** are in `msu_overhead/results/run3/`; start with `n1.report.txt`.
