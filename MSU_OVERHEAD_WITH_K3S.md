`-k3s` is added to msu-collect and the evaluation is repeated: on this cluster it raises msu-collect's CPU cost from 1.2–2.8% to about 11–12% of one core per node, with memory and disk essentially unchanged apart from a 145 MB transient per `kubectl` call. All 1,664 `-k3s` samples collected during the run succeeded. Nothing is committed; the changes are in the repo working tree.

## What `-k3s` collects

It adds 13 commands to the end of every A section: 11 `kubectl` and 2 `etcdctl`.

- **Kubernetes:** nodes, pods, daemonsets/deployments/replicasets, PVC/PV/storage classes/volume attachments, non-`Normal` events, `top node`, `top pod`, API server `/readyz`.
- **KubeVirt:** VMIs and their replica sets.
- **Longhorn:** nodes, volumes, engines, replicas, instance managers and settings as tables, plus `nodes.longhorn.io -o yaml` for the per-disk reserved/scheduled/available figures that ticket 4027 turned on.
- **etcd:** `endpoint status` and `endpoint health` for the embedded cluster.

Three choices of mine that you may want to change:

- **Grouped per component.** Each `kubectl` start costs about 0.3 CPU-seconds whatever it asks for, so 11 invocations cover what would otherwise be 22. Roughly, one command per resource would double the cost.
- **`Normal` events excluded.** The full event list here is 240 KB and would be re-read every 30 s; non-`Normal` is 22 KB. The detach/remount loop in the ticket showed up as `Normal` events, so say if you want them in despite the size.
- **Bounded against a hung API server.** Each command is killed after 15 s, and after one command fails slowly (5 s or more) the rest are skipped for that pass and recorded as skipped. Without this a dead API server would stall the whole collection loop.

The recorded `cmd` is always the plain `kubectl …` / `etcdctl …`; on EVE-OS it is run as `eve exec kube kubectl …`, elsewhere as `kubectl` or `k3s kubectl`.

## Evaluation: without → with `-k3s`

|                                          | Node 1           | Node 2           | Node 3           |
| ---------------------------------------- | ---------------- | ---------------- | ---------------- |
| CPU, share of one core                   | 2.8% → 12.4%     | 1.4% → 12.0%     | 1.2% → 10.8%     |
| CPU per A pass                           | 0.85 → 4.26 s    | 0.40 → 4.09 s    | 0.35 → 3.65 s    |
| A pass duration (median)                 | 1.1 → 4.4 s      | 0.5 → 4.1 s      | 0.4 → 3.8 s      |
| Node-wide busy cores, running vs stopped | +0.028 → +0.133  | +0.014 → +0.112  | +0.012 → +0.123  |
| Hypervisor view of the node VM, cores    | +0.020 → +0.152  | +0.016 → +0.147  | +0.011 → +0.152  |
| msu-collect RSS                          | 14.5 → 13.2 MB   | 13.2 → 14.6 MB   | 13.1 → 11.8 MB   |
| Largest forked command, peak RSS         | 2.3 → 145 MB     | 2.2 → 145 MB     | 2.2 → 145 MB     |
| Output written                           | 25.7 → 25.6 kB/s | 14.6 → 15.6 kB/s | 13.1 → 14.4 kB/s |

- **CPU:**
  - The added cost is 3.3–3.7 CPU-seconds per A pass on every node regardless of node size, because the queries are cluster-wide.
  - Two thirds to three quarters of it lands on CPUs 1–5, not CPU 0, because `eve exec` moves the command it runs into the root cgroups. CPU 0 gains 2.9–4.5 points (1.0–2.4 without `-k3s`).
  - Load induced in the API server and etcd is not distinguishable from noise.
- **Memory:** msu-collect itself is unchanged. Each `kubectl` peaks at about 145 MB for the ~0.3 s it runs, one at a time, and is charged to the root memory cgroup rather than the EVE services limit.
- **Disk:** 85 kB more output per A pass; write IOPS, utilisation and iowait show no change.
- **Cadence:** the loop sleeps a full interval after every pass, so A passes end up about 34 s apart instead of 31 s.

## State of things

- **Repo:**
  - The feature is in `pkg/msucollect/k3s.go`, with small changes to `exec.go`, `sources.go`, `collector.go`, `run.go` and `cmd/msu-collect/main.go`.
  - `k3s_test.go` holds unit tests and an opt-in live test (`MSU_K3S_LIVE=1`), which passed on node 3.
  - Both READMEs, `COLLECTOR_SUMMARY.md` and the analyst tool reference are updated.
- **`MSU_OVERHEAD.md`:** I appended a "With `-k3s` (run 2)" section to the file you created; your text above it is untouched.
- **`msu_overhead/` in the repo:** I treated your copy as the current one. It now has the run-2 results, a sampler that tracks forked-command peak RSS, and analysis based on process-tree CPU (the first run's cgroup accounting cannot see `kubectl`). `~/msu_overhead` is now the stale original.
- **Nodes:** all three now run the `0.2.2+k3s-dev` build with `-k3s`. The first run's capture is kept on each node as `/persist/msu-collect/archive-20261130T123058Z-msu.cbor`.

Run-2 details are in `msu_overhead/results/run2/`; start with `n1.report.txt`, which lists the wall time and output size of each `-k3s` command.
