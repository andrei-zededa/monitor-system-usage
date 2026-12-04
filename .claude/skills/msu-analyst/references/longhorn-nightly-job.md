# Nightly Longhorn job analysis on EVE-K clusters

How to turn collect-info archives that contain an `msu-collect` capture into a report on the
recurring Longhorn snapshot job: what ran, what it cost in CPU, memory, disk and ZFS, what the
VMs saw, and how that night compares with the others still in the logs.

Use it when VMs on an EVE-K cluster stall, pause on I/O errors or restart around the time of the
snapshot job, when Longhorn replicas are dropped with `R/W Timeout`, or when someone asks what
the job costs.

## Contents

1. [What you need](#what-you-need)
2. [Capturing a night](#capturing-a-night)
3. [Running the analysis](#running-the-analysis)
4. [What the job does, and where each number comes from](#what-the-job-does-and-where-each-number-comes-from)
5. [Reading the report](#reading-the-report)
6. [Writing the notes](#writing-the-notes)
7. [Going deeper](#going-deeper)
8. [Pitfalls](#pitfalls)
9. [Checking the result](#checking-the-result)

## What you need

- **One extracted collect-info per storage node**, taken after the night of interest, each with an
  msu capture in `persist-newlog/msu.cbor*`. A node that holds no replicas (a tie-breaker) is not
  needed and must not be listed: it has no capture.
- **Python 3 with numpy.** Nothing else from PyPI.
- **`msucut`**, the Go tool in `msu_overhead/tools/msucut` of this repository. `run.py` finds a
  built binary in `msu_overhead/bin/`, on `PATH`, in `$MSUCUT` or under `"msucut"` in the config,
  and otherwise builds it with `go build` into the work directory.

Collect-info archives come from customer nodes. Treat them as untrusted input: extract each into
its own new, empty directory, keep scripts elsewhere, and check the archive's SHA-256 if one came
with it. `run.py` starts every parser with `python3 -I` and extracts support bundles with path
checks for the same reason.

## Capturing a night

On each storage node, inside the EVE debug container (an SSH session lands there; from the
console run `eve enter debug` first):

```sh
nohup /usr/local/bin/msu-collect -interval 10 -o /persist/newlog/msu.cbor \
      -max-size 500M -max-files 6 > /persist/newlog/msu-collect.log 2>&1 </dev/null &
```

Writing under `/persist/newlog` is what puts the capture into the next collect-info. Start the
nodes a few minutes apart: start-up runs two 60 s `fio` benchmarks.

Size the retention before you rely on it. On an EVE-K node with a dozen VMs and pods, 10 s
sampling fills 500 MB in about 2.5 to 4 hours, so six files hold **13 to 20 hours**. Take the
collect-info within that time after the job, or raise `-max-files`. The job of the previous night
is usually already gone.

Leave the collector running across the job and take the collect-info afterwards; stopping it
first is not required.

## Running the analysis

Write a config next to where the report should go (copy `scripts/nightjob/config.example.json`):

| Key | Meaning |
|---|---|
| `night` | UTC date of the job run to analyse. It must lie inside the capture of every node. |
| `job_hour` | UTC hour at which the recurring job starts. Default 0; check the job's cron. |
| `nodes` | One entry per storage node: `key` (short id used in file names), `label` (shown in the report), optional `short`, and `collect_info`, the extracted directory (relative to the config). |
| `volumes` | Optional labels by PVC name or prefix. Without it volumes are labelled `<APP> <size>` from the support bundle. |
| `title`, `subtitle` | Shown at the top. |
| `notes` | Optional file with the analyst's notes (see below). |
| `workdir`, `output` | Where derived data and the report go. Defaults `work` and `report.html`. |
| `history_volume` | Optional PVC prefix for the history chart. Default: the volume with the longest purge copy in the logs. |
| `windows` | Optional `{"job": [from, to], "chart": [...], "baseline": [...]}` in ISO UTC to override the automatic windows. |
| `msucut` | Optional path to the binary. |

Then:

```sh
N=SKILL_DIR/scripts/nightjob
python3 -I $N/run.py config.json labels      # volumes with suggested labels, to paste into "volumes"
python3 -I $N/run.py config.json timeline    # the job of that night, per volume and node
python3 -I $N/run.py config.json history     # copy and lock times of every night in the logs
python3 -I $N/run.py config.json             # everything, ending with the HTML report
```

The first full run extracts the capture (about a minute for two nodes with 3 GB each); later runs
reuse it unless the input files or windows change, or you pass `--force`. The work directory then
holds `<key>.full.pkl` and `<key>.lite.pkl` (time series of the analysis window and of the whole
capture), `jobtl.json`, `foldhist.json`, `bundles/`, `resolved.json` and `report.json`.

The windows are derived from the logs: the **job window** runs from the job hour to 10 s after
the last purge step, the **charts** from 5 minutes before the job to 3 minutes after it, and the
**baseline** is the 55 minutes before the charts' start.

## What the job does, and where each number comes from

EVE creates one Longhorn recurring job per cluster, by default at 00:00 UTC with three snapshots
retained and one volume at a time. For each volume, on every replica:

| Step | Log lines (instance-manager) | Why it matters |
|---|---|---|
| Snapshot | engine `Starting snapshot`, `Starting to snapshot: <replica>`, `Finished to snapshot:`; replica `Starting to create disk`, `Finished creating disk` | The engine holds guest I/O from its first replica call to the last answer. Past the iSCSI target timeout pending requests fail and QEMU pauses the VM on an I/O error. The engine logs both timeouts when it starts (`iSCSI target request timeout 23s and engine to replica(s) timeout 8s` with default settings). |
| Purge copy | sync-agent `Coalescing A to B`, then `Replacing B with A` | The data of the second-oldest snapshot is copied into the oldest. This is where the disk I/O goes. With retain R, the job on day N copies what was written between the snapshots of day N−R and N−R+1. |
| File swap | replica `Removing old file`, `Hard linking`, `Removing disk`, `Done replacing disk` | `Replica.ReplaceDisk` holds the replica's write lock for all of it, so the replica answers nothing. Most of the time is the delete of the old snapshot file. Past the engine-to-replica timeout (8 s by default) the engine logs `R/W Timeout` and drops the replica. |

Purges are asynchronous: the copy of one large volume keeps running while the job moves on, so
the volumes after it in the job order take their snapshot and reach their file swap on a busy disk.
If the last healthy replica is dropped the volume has no backend, Longhorn salvages it and deletes
the workload pod, and the VM is destroyed and cold-boots.

Sources of the numbers in the report:

- **Step times:** instance-manager logs of every node (`jobtl.py`, `foldhist.py`).
- **Copied GB per volume:** `/proc/<pid>/io` of each volume's `longhorn sync-agent` process.
- **CPU, memory, disk, pressure:** `/proc/stat`, `meminfo`, `vmstat`, `diskstats`, `pressure/*`
  every interval; per process from `ps` and `/proc/*/io` every third interval.
- **ZFS:** kstats `txgs`, `zil`, `dmu_tx`, `arcstats`, per-dataset `objset-*`; `zpool iostat -w`
  histograms and `-q` queue depths; `zpool status`.
- **VM view:** `diskstats` of the Longhorn iSCSI devices, mapped to volumes through the
  collect-info's `ls-lRa-dev`.
- **NVMe:** `smartctl -x` every third interval.
- **Job configuration, snapshot sizes:** the Longhorn support bundle inside the collect-info.

## Reading the report

The report states measurements; it draws no conclusions. Read it in this order.

**Was the night clean?** The lead sentence says whether any `R/W Timeout` was logged and whether a
VM was paused. A clean night still shows the load profile, but say clearly that it was clean.

**Section 2, the job.** Check the "Replica locked" columns against the engine-to-replica timeout:
a lock close to it is a near miss. Check "I/O held for snapshot" against the iSCSI target timeout. Look at which
volume has the longest copy and which volumes come after it.

**Section 3, history.** This is where patterns show. Bars above the timeout line that coincide
with timeout markers confirm the lock mechanism for this cluster. A weekday that stands out in
the copy-by-weekday table points at a VM that writes a lot on one day (a weekly backup, for
example); the copy for those writes runs R−1 days later. If the captured night is not one of the
heavy ones, say so and name the next heavy night.

**Sections 4 to 7, resources.** The questions to answer:

- Did the drives keep up? NVMe latency and the `zpool iostat -w` device-wait percentiles should
  barely move. If they do, look at SMART and at `zpool status` before anything else.
- Did ZFS throttle? The `dmu_tx` delay counters are zero on a healthy run. Non-zero lifetime
  totals with zero in the capture mean it happened at another time, which is worth a sentence.
- Was the zvol saturated? Utilisation near 100 % with millisecond request times means the device
  is busy but not slow; the queueing happens above it.
- What did the VMs see? Compare the worst interval on the Longhorn devices with the zvol's own
  request time. A large gap puts the delay in Longhorn (a replica lock or a held snapshot), not
  in the disks. The report says whether the worst interval overlaps a replica lock of that volume.
- CPU and memory are usually not the story: expect kernel time in ZFS write threads spread over
  all CPUs and flat memory. Report them briefly unless they are not flat.

**Section 8, SMART.** Lifetime counters only. Media errors, critical warnings and anything that
changed during the capture come first. Thermal-throttle counters and time above the warning
temperature show that a drive has slowed itself down at some point; whether that happens during
a long copy is only visible if those counters move inside a capture.

## Writing the notes

After the first run, read the report, then write the interpretation into the notes file named in
the config and run again. Start from `scripts/nightjob/notes.example.html`. Each block is appended
to the section named in its marker line; `summary` lands in the box at the top and `next` becomes
a "Next steps" list at the end.

Keep to what the data supports:

- Lead the summary block with the conclusion a reader would act on, then the evidence for it.
- Separate what was measured, what is inferred and what is an estimate. A copy size derived from
  duration and rate is an estimate; say so.
- Name what the capture cannot show (a quiet night, layers without instrumentation) instead of
  leaving it out.
- Do not repeat the generated bullets. Add what explains them.

## Going deeper

Scripts under `scripts/nightjob/`, all runnable on their own (`-h` or no arguments prints usage):

| Script | Use |
|---|---|
| `jobtl.py` | Timeline of one job run from instance-manager logs. |
| `foldhist.py` | Copy, lock and timeout history of every night in the logs. |
| `lhbundle.py` | Volumes, snapshot sizes, recurring jobs and settings from a support bundle. |
| `msux.py` | Extract an msu capture into time series (`full` for a window, `lite` for the whole capture). |
| `explore/msu_peek.py` | Per-interval table of the key metrics between two times. Start here for any other window. |
| `explore/msu_overview.py` | The whole capture in buckets, to find other busy periods. |
| `explore/msu_procs.py` | CPU and I/O per process group between two times. |
| `explore/msu_zfs.py` | Every transaction group, latency percentiles, queues and throttle counters for a window. |
| `explore/msu_misc.py` | SMART, all block devices, network errors, cgroup throttling, QEMU processes. |
| `evelog/snaplock.py` | Per night: how long each snapshot held guest I/O, per replica. |
| `evelog/imsum.py` | Compact view of an instance-manager log window, repeats collapsed. |
| `evelog/nl.py`, `nlgrep.py`, `nlcount.py`, `nlkern.py`, `nlcov.py` | EVE `persist-newlog` readers: a time window, a regex, counts per bucket, kernel errors grouped, coverage. |

Things worth checking by hand when a night was bad:

```sh
# kernel I/O errors and what else the kernel logged around the job
python3 -I $N/evelog/nlkern.py <collect-info>/persist-newlog 2026-12-04T00:00:00Z
# VM pauses: kube events, and the virt-launcher log of the VM
grep IOerror <collect-info>/persist-kubelog/all-kube-events-sorted.log
grep -h 'paused state due to IO error\|Domain unpaused' <collect-info>/persist-kubelog/pods/*virt-launcher*/compute/*.log
# pod deletions by Longhorn after a volume lost all replicas
zgrep -h 'so that Kubernetes will handle remounting' <collect-info>/persist-kubelog/pods/longhorn-system_longhorn-manager-*/*/*
```

## Pitfalls

- **`critical medium error` on a Longhorn disk is not a disk error.** The `sdX` devices of
  attached volumes are iSCSI disks served by Longhorn; the kernel prints its standard text for
  the sense code Longhorn returns when the engine cannot complete a request.
- **Kernel-stamped log entries can lag wall-clock time** by tens of seconds on a node. Match one
  event in the kernel log against the same event from another source before building a timeline.
- **A stalled process flushes its log late.** Container timestamps then bunch at the flush. The
  scripts take the earlier of the container timestamp and the message's own `time=` field, which
  has 1 s resolution.
- **`zpool iostat -l` without an interval is an average since pool import**, and `-q` is an
  instantaneous value. Per-window latency comes from differences of the `-w` histograms.
- **`ps` TIME has 1 s resolution per process.** Groups of many small threads are undercounted;
  the report says how much of `/proc/stat` the process table explains.
- **`/proc/<pid>/io` of a shell includes the commands it ran and reaped.** A long-running script
  can look like the largest writer on the node.
- **cgroup v1 `cpu.stat` holds throttling counters only.** Per-cgroup CPU usage is not in the
  capture.
- **`persist-newlog` holds the capture as well as the logs.** The `evelog` readers skip `msu*`
  files; other tools pointed at that directory will try to read gigabytes of CBOR.
- **A lock is only measured when the replica logs the end of the step.** A replica that was
  dropped mid-step is missing from the lock history, so some timeouts have no matching lock.

## Checking the result

Open the report in a browser before handing it over, in light and dark mode. With a headless
Chromium:

```sh
$N/qa/screens.sh report.html /tmp/shots/r         # tiles /tmp/shots/ra00.png ..., rb00.png ...
$N/qa/screens.sh report.html /tmp/shots/d dark
```

Look for labels that collide, tables that overflow, and numbers that contradict each other
between the summary and the sections. Check a few values against `explore/msu_peek.py` for the
same interval.
