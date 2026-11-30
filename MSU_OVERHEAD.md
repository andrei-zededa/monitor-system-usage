The cluster is deployed and working, msu-collect is running on all three nodes, and its steady-state footprint is small: 1.2–2.8% of one core, about 13–15 MB of RAM, and 13–26 kB/s of output. The startup is the expensive part: every start costs about two minutes of heavy disk and CPU load.

## Steady state (10 s interval, measured over ~25 min of running per node)

|                                                                        | Node 1                 | Node 2                 | Node 3                 |
| ---------------------------------------------------------------------- | ---------------------- | ---------------------- | ---------------------- |
| Network interfaces / memory cgroups                                    | 54 / 141               | 26 / 64                | 23 / 56                |
| **CPU**, share of one core                                             | 2.8%                   | 1.4%                   | 1.2%                   |
| CPU per ~30 s cycle                                                    | 0.88 s                 | 0.42 s                 | 0.37 s                 |
| **Memory**, msu-collect RSS                                            | 14.5 MB                | 13.2 MB                | 13.1 MB                |
| Peak for the whole process tree (incl. forked commands, kernel memory) | 20.9 MB                | 18.2 MB                | 18.2 MB                |
| **Disk**, output written                                               | 25.7 kB/s (2.2 GB/day) | 14.6 kB/s (1.3 GB/day) | 13.1 kB/s (1.1 GB/day) |
| Extra writes seen at the node's disk                                   | +29 kB/s               | +17 kB/s               | +15 kB/s               |

- **CPU:**
  - It lands on one shared core. The EVE debug container is pinned to CPU 0 together with all EVE services, and that CPU was already 29–42% busy; msu-collect adds 1.0–2.2 points.
  - 94% of it is the 30-second "A" pass, mostly the commands it forks (about 500 per pass on node 1, nine per interface). Cost scales with interfaces at roughly 15 ms of CPU per interface per pass.
  - On node 1, 180 of those commands fail every time (`ethtool --phy-statistics`, `-g`, `-c` on veth/bridge interfaces).
- **Memory:**
  - The README's "~1–2 MB" is not what it uses; it is 13–15 MB.
  - There was no growth trend: nodes 2 and 3 stayed flat, node 1 stepped from 13.0 to 14.5 MB and held.
  - On top of that, 3.8 MB of RAM is taken permanently by the packages it installs, because the container's root filesystem is tmpfs.
- **Disk:**
  - Data is fsynced about once a minute; there are no disk reads.
  - Write IOPS, device utilisation and iowait showed no measurable change (+0.1 ± 1.9 IOPS on a baseline of 47).
  - Without `-max-size` (the default) the file grows without bound at the rates above. I ran it with `-max-size 200M -max-files 3`, a 600 MB cap that holds roughly 6.5 h of history on node 1 and 11–13 h on the others.
  - The hypervisor counts about twice as many extra bytes as the guest does (+51 / +35 / +30 kB/s). I did not find out why.

## Startup (every start, ~122 s)

| Phase    | What happens              | Impact per node                                                           |
| -------- | ------------------------- | ------------------------------------------------------------------------- |
| 0–10 s   | `apk add` of 9 packages   | negligible                                                                |
| 10–70 s  | `fio` on `/persist/vault` | 42–52 MB/s, 4,500–11,000 write IOPS, disk ~67% busy; about 2.4 GB written |
| 70–130 s | `fio` on `$HOME`          | CPU 0 at 100% for 60 s and 272 MB of RAM, no disk I/O                     |

- `$HOME` is tmpfs on EVE, so the second benchmark measures RAM, not a disk.
- Total CPU for the init is 53–59 s per node.
- On nodes 2 and 3 the EVE services memory cgroup was already at its 6.5 GiB limit, so the init forced about 200 MiB of page cache out of it. Steady state caused no limit hits.

## How far to trust this

Three independent views agree on CPU: the dedicated-cgroup counters, a running-vs-stopped comparison of node-wide counters (+0.028 / +0.014 / +0.012 cores), and the hypervisor's view of each VM (+0.020 / +0.016 / +0.011 cores, all on vCPU 0).

One gap in coverage: on EVE-K the VM process is `qemu-kvm`, which msu-collect's `qemu-system` name match does not find. Its per-VM / per-vCPU collection therefore did nothing here and is not in these numbers.

## What I changed along the way

- **Ubuntu image pin:** `noble/20260518` returned 404 upstream, so the Ubuntu VM could not start. I bumped `images.tf` to `noble/20261017` (URL, SHA-256, size; amd64 and arm64). The zedcloud provider cannot update an image in place, so I made the same change through the ZedCloud API and refreshed state. Both apps are now `ONLINE`.
- **Provider drift left alone:** a plain `tofu plan` shows six in-place "changes" (`device_id -> null` and similar read-back drift on network instances, the volume and both app instances). I did not apply them.
- **Cloud URL:** passed as `TF_VAR_ZEDEDA_CLOUD_URL`; `terraform.tfvars` is untouched.
- **msu-collect binary:** built statically from the v0.2.2 tree, because the prebuilt one in the repo is dynamically linked and does not run on EVE-OS.
- **msu-collect on the nodes:** it runs from `/persist/msu-collect/` (not the README's `keepSentQueue` path), inside a child cgroup `eve/services/debug/msu-collect`. The capture has three 5-minute gaps from the measurement, and it will not survive a node reboot.
- **On this machine:** an ssh-agent on `~/.ssh/agent.sock`, a new `~/.ssh/known_hosts` (jump host and target accepted on first use), and the zedamigo provider under `~/.terraform.d/plugins`.

Everything from the measurement is in `~/msu_overhead/results/run1/`; start with `n1.report.txt`, `n2.report.txt`, `n3.report.txt` and `host.report.txt`. The tooling is in `~/msu_overhead/scripts` and `~/msu_overhead/tools`.

## With `-k3s` (run 2)

Same cluster and the same 45-minute schedule, with msu-collect built from the working tree that adds the `-k3s` option (`-interval 10 -k3s -max-size 200M -max-files 3`). `-k3s` adds 13 commands to the end of every A pass: 11 `kubectl` and 2 `etcdctl`. All 1,664 of those samples (42 or 43 passes per node) succeeded.

Each cell is without `-k3s` (run 1) → with `-k3s` (run 2).

|                                                         | Node 1               | Node 2               | Node 3               |
| ------------------------------------------------------- | -------------------- | -------------------- | -------------------- |
| **CPU**, share of one core                              | 2.8% → 12.4%         | 1.4% → 12.0%         | 1.2% → 10.8%         |
| CPU per A pass                                          | 0.85 → 4.26 s        | 0.40 → 4.09 s        | 0.35 → 3.65 s        |
| A pass duration, median                                 | 1.1 → 4.4 s          | 0.5 → 4.1 s          | 0.4 → 3.8 s          |
| Time between A passes                                   | 31.2 → 34.6 s        | 30.6 → 34.1 s        | 30.5 → 33.8 s        |
| Node-wide busy cores, running vs stopped                | +0.028 → +0.133      | +0.014 → +0.112      | +0.012 → +0.123      |
| Hypervisor view of the node VM, cores                   | +0.020 → +0.152      | +0.016 → +0.147      | +0.011 → +0.152      |
| **Memory**, msu-collect RSS                             | 14.5 → 13.2 MB       | 13.2 → 14.6 MB       | 13.1 → 11.8 MB       |
| Largest forked command, peak RSS                        | 2.3 → 145 MB         | 2.2 → 145 MB         | 2.2 → 145 MB         |
| **Disk**, output written                                | 25.7 → 25.6 kB/s     | 14.6 → 15.6 kB/s     | 13.1 → 14.4 kB/s     |
| Extra writes seen at the node's disk                    | +29 → +27 kB/s       | +17 → +14 kB/s       | +15 → +9 kB/s        |

- **CPU:**
  - `-k3s` costs 3.3 to 3.7 CPU-seconds per A pass on every node, whatever the node's size, because the queries are cluster-wide. That is about 10 points of one core on top of the base cost.
  - Almost all of it is `kubectl` starting up: about 0.3 CPU-seconds per invocation, and a one-line `get nodes` costs nearly as much as the largest listing. This is why resource types are grouped per component: 11 invocations cover what would otherwise be 22.
  - Two thirds to three quarters of the added load does not land on CPU 0. `eve exec` moves the command it runs to the root cgroups, so `kubectl` runs on any vCPU: CPUs 1-5 gain +0.084 to +0.088 cores, CPU 0 gains 2.9 to 4.5 points (1.0 to 2.4 without `-k3s`).
  - Load induced in the API server and etcd is not distinguishable: the node-wide increase matches the CPU of msu-collect's own process tree to within the noise (0.015 cores or less).
- **Memory:**
  - msu-collect itself is unchanged at 11 to 15 MB.
  - Each `kubectl` peaks at about 145 MB of RSS for the roughly 0.3 s it runs, one at a time, so for about 3 s out of every 34 s there is a 145 MB process. Because of the cgroup move it is charged to the root memory cgroup, not to the EVE services limit.
  - `etcdctl` peaks at 26 MB, the `ctr` lookup inside `eve exec` at 23 MB.
- **Disk:**
  - 85 kB more output per A pass. The rate per second barely moves, because the passes are also further apart.
  - No measurable change in write IOPS, device utilisation or iowait.
- **Cadence:** the collection loop sleeps a full interval after every pass, so the longer A pass stretches the cycle by about 3.4 s (11%). The B samples that follow an A pass are about 14 s after the previous ones instead of 10 s.

The startup cost is the same as in run 1 (two 60 s `fio` runs), except that `apk add` has nothing left to install.

Results are in `msu_overhead/results/run2/`: `n1.report.txt`, `n2.report.txt`, `n3.report.txt` and `host.report.txt`.
