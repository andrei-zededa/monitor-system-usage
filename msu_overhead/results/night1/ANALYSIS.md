The Longhorn snapshots at midnight cost almost nothing on this cluster, and the write burst you can see at 00:00 is the k3s etcd snapshot, not Longhorn. The expensive Longhorn operations (snapshot checksums and purge) did not run this night, so this capture does not show them.

## a) Status at 07:01 UTC

- **Cluster:** 3 nodes `Ready`, both app instances `ONLINE` in ZedCloud, all 4 Longhorn volumes `attached/healthy`.
- **Writer:** finished at 19:33:27 as planned (100.00 GiB, 52,512 files, 7,202 s).
- **msu-collect:** still running on all three nodes after 13 h 52 min, no sampling gap over 12.5 s.

## b) Collection

- **msu-collect** stopped cleanly with SIGTERM at 07:02:34–07:03:03.
- **CBOR:** 7 segments, 3.36 GB raw, downloaded; SHA-256 matches the nodes for every file.
- **collect-info:** one archive per node (9.5–14.4 MB), checksums match; they include the Longhorn support bundle and pod logs.
- The cluster is still healthy afterwards. Nothing was deleted on the nodes.

## c) What midnight looks like

The recurring job took 4 snapshots between 00:00:01 and 00:00:21. The 200 GiB volume's snapshot took 91 ms across all three replicas. No data is copied: the old head file is hard-linked under the snapshot name and a new empty head is created.

Totals for the 30 s around midnight, with a normal 30 s window (22:00–23:59 median) in brackets:

|                                | node 1       | node 2        | node 3       |
| ------------------------------ | ------------ | ------------- | ------------ |
| CPU busy, share of 6 CPUs      | 10.4% (8.7%) | 11.2% (10.2%) | 8.8% (7.0%)  |
| Written to each mirror disk    | 94 MB (21)   | 101 MB (22)   | 102 MB (22)  |
| Logical writes, etcd zvol      | 38 MB (4.5)  | 41 MB (4.6)   | 40 MB (4.5)  |
| Logical writes, Longhorn zvol  | 2.6 MB (0.5) | 2.8 MB (0.5)  | 5.1 MB (0.5) |
| ZIL commits                    | 890 (574)    | 888 (575)     | 1,041 (565)  |
| Largest ZFS transaction group  | 72 MB (4.4)  | 76 MB (4.7)   | 76 MB (4.6)  |
| Longest transaction group sync | 115 ms (18)  | 108 ms (17)   | 120 ms (18)  |
| I/O pressure "some"            | 5.3% (4.0%)  | 3.8% (2.9%)   | 4.7% (3.6%)  |

- **CPU:** 2–3.4 extra CPU-seconds per node. Nodes 1 and 2 stay inside the normal spread; node 3, which ran the job pod, had its busiest 30 s of the two-hour baseline by 0.6 CPU-seconds.
- **Memory:** `MemAvailable` moved by less than 90 MiB and stayed in its normal range. ARC stayed at 1.06 GiB, with no reclaim and no memory pressure.
- **Disk:** the burst lasts one 10 s interval (7.5–7.9 MB/s per disk against 0.7). Write latency on the disks went from 0.25 ms to at most 0.48 ms.
- **ZFS:** one large transaction group per node, no write throttling, pool `ONLINE` with zero errors all night.
- **Attribution:** `k3s server` wrote 37–42 MB in that interval. The k3s log shows it saving a 32–33 MB etcd snapshot at 00:00:00–00:00:04 on each node (k3s default schedule, 00:00 and 12:00). Each disk sees about twice that because the write is synchronous and goes through the ZIL first.

For scale, the only other events of the idle night came from the Ubuntu guest:

| Time        | Cause                                             | Writes to the Longhorn zvol, per node |
| ----------- | ------------------------------------------------- | ------------------------------------- |
| 00:00       | Longhorn snapshots, 4 volumes                     | 2–5 MB                                |
| 01:41       | `apt-daily` in the guest                          | 327 MB                                |
| 06:25       | `apt-daily-upgrade` and `cron.daily` in the guest | about 100 MB                          |
| 17:33–19:33 | the 100 GiB fill, for reference                   | 461 MB every 30 s                     |

## What this night did not exercise

These come from the logs and the Longhorn v1.9.1 source; none of it was measured.

- **Checksums:** every snapshot still has `checksum: null`. The integrity cron (`0 0 */7 * *`) ran at 00:00:00.003, 1.7 s before the first snapshot existed, and it skips system snapshots. Its next run is 8 December 00:00, when it should read the snapshot data on every replica.
- **Purge:** the instance-manager logs show no purge or coalesce after 17:28. With `retain 3` (set in `pkg/pillar/kubeapi/longhornsnap.go`), the first deletion comes with the fourth snapshot, on 4 December 00:00.
- **That first purge may be large:** the 200 GiB volume has a removed, empty system snapshot from the initial replica rebuild sitting under the 104 GiB user snapshot. The engine removes such a snapshot by copying its child's data into it, so I expect about 104 GiB read and written on each node. A replica rebuild, for example after a node reboot, triggers the same purge.
- **Guest I/O:** the VM was idle at midnight, so the effect of a snapshot on in-flight guest writes was not observed.

Both can be measured without waiting: shorten `storage.longhorn.snapshot.cron` while the VM writes between snapshots, and move `snapshot-data-integrity-cronjob` to just after one.

## Also noticed

- `longhorn-manager` on nodes 1 and 3 logs `Failed to sync Longhorn node … no node name provided to check node down or deleted` about 1,000 times an hour all night; node 2 does not.
- An idle node writes 0.7 MB/s to each disk with 18.5 flushes/s, all from etcd, and shows 3–4% I/O pressure around the clock.

## Files

- **Raw data:** `~/msu_captures/overnight-20261130/` (`nN-msu/`, `nN-collect-info/`, 719 MB).
- **Analysis outputs:** `msu_overhead/results/night1/` in the msu repo; start with `summary.txt`.
- **Tools:** `msu_overhead/tools/msucut/` and `msu_overhead/scripts/night_*.py`, untracked in the same repo.
