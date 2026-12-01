package msucollect

import (
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// zfsKstatDir is where OpenZFS publishes its kernel statistics.
const zfsKstatDir = "/proc/spl/kstat/zfs"

// Limits for the zpool commands. They ask the kernel module for pool
// state, which can block when a pool is suspended, and the collection loop
// must not block with it. See collectGuarded.
const (
	// zfsCmdTimeout is the limit after which a zpool command is killed.
	zfsCmdTimeout = 10 * time.Second

	// zfsSlowFailure: once a zpool command has failed after running this
	// long, the remaining ones of the same A section are skipped.
	zfsSlowFailure = 3 * time.Second
)

// zfsGlobalKstats are the module-wide kstat files read in every B section
// while at least one pool is imported.
//
//   - arcstats: size and target of the ARC, hits and misses, memory
//     throttling. The ZFS counterpart of /proc/meminfo: the ARC is not page
//     cache and does not show up there as such.
//   - zil: intent log activity, i.e. the synchronous writes (fsync, O_SYNC)
//     of everything stored in the pool.
//   - dmu_tx: transaction assignment, with the counters that tell when and
//     why writers were delayed or throttled.
var zfsGlobalKstats = []string{"arcstats", "zil", "dmu_tx"}

// zfsPoolKstats are the per-pool kstat files read in every B section. The
// objset-* files are added to them: one per mounted dataset or zvol, with
// its name and its read/write operation and byte counters. They are what
// makes a "top by dataset" possible.
var zfsPoolKstats = []string{"state", "iostats"}

// zfsPoolKstatsA are the per-pool kstat files read in every A section.
//
// txgs holds one line per recent transaction group with the bytes dirtied,
// read and written and the time spent open, quiescing, waiting and syncing.
// It covers the last zfs_txg_history groups (100 by default, several
// minutes), so nothing is lost at the A cadence, and it is too large to be
// read every interval.
var zfsPoolKstatsA = []string{"txgs"}

// zpoolCmds are the zpool invocations made in every A section while at
// least one pool is imported, given as the arguments that follow "zpool".
// Without a pool argument they report on every imported pool.
var zpoolCmds = [][]string{
	// Per vdev: operations and bandwidth, average latencies split into
	// disk and queue wait (-l), and the current depth of every I/O queue
	// (-q). Throughput and latency are averages since the pool was
	// imported; the queue depths are instantaneous. Exact per-device
	// counters come from /proc/diskstats.
	{"iostat", "-v", "-l", "-q", "-p"},

	// Latency histograms per pool. They are cumulative counts, so the
	// difference between two samples is the latency distribution of the
	// time in between.
	{"iostat", "-w", "-p"},

	// Health, read/write/checksum error counts and slow I/Os per vdev
	// (-s), scrub and resilver progress.
	{"status", "-s", "-p"},
}

// discoverZFSPools returns the names of the imported pools.
func discoverZFSPools() []string {
	return discoverZFSPoolsIn(zfsKstatDir)
}

// discoverZFSPoolsIn lists the pools that have a directory under kstatDir,
// sorted. The directory itself exists as soon as the zfs module is loaded,
// with only its module-wide files in it, so this is also how "ZFS is in
// use" is told apart from "ZFS is merely available".
func discoverZFSPoolsIn(kstatDir string) []string {
	entries, err := os.ReadDir(kstatDir)
	if err != nil {
		return nil
	}
	var pools []string
	for _, e := range entries {
		if e.IsDir() {
			pools = append(pools, e.Name())
		}
	}
	sort.Strings(pools)
	return pools
}

// discoverZFSKstatFiles returns the kstat files to read in every B section
// and the ones to read in every A section for the given pools. Both are
// empty when there is no pool.
func discoverZFSKstatFiles(kstatDir string, pools []string) (bFiles, aFiles []string) {
	if len(pools) == 0 {
		return nil, nil
	}
	for _, name := range zfsGlobalKstats {
		bFiles = append(bFiles, filepath.Join(kstatDir, name))
	}
	for _, pool := range pools {
		dir := filepath.Join(kstatDir, pool)
		for _, name := range zfsPoolKstats {
			bFiles = append(bFiles, filepath.Join(dir, name))
		}
		objsets, _ := filepath.Glob(filepath.Join(dir, "objset-*"))
		sort.Strings(objsets)
		bFiles = append(bFiles, objsets...)
		for _, name := range zfsPoolKstatsA {
			aFiles = append(aFiles, filepath.Join(dir, name))
		}
	}
	return bFiles, aFiles
}

// zpoolPrefix returns the command prefix that runs zpool in the current
// environment:
//
//   - "zpool" when it is in PATH (a regular host);
//   - "chroot <dir> zpool" for the first of hostRoots that has the binary.
//     This is the EVE-OS debug container: it has no ZFS tools of its own but
//     has the host's root file system, with them, mounted at /hostfs;
//   - "eve exec pillar zpool" when only the eve helper is there;
//   - the bare name otherwise, so that the "executable file not found"
//     error is recorded in the samples like any other failure.
func zpoolPrefix(lookPath func(string) (string, error), fileExists func(string) bool, hostRoots []string) []string {
	if _, err := lookPath("zpool"); err == nil {
		return []string{"zpool"}
	}
	if prefix := hostRootPrefix("zpool", fileExists, hostRoots); prefix != nil {
		return prefix
	}
	if _, err := lookPath("eve"); err == nil {
		return []string{"eve", "exec", "pillar", "zpool"}
	}
	return []string{"zpool"}
}

// hostRootPrefix returns "chroot <dir> <tool>" for the first of hostRoots
// that has the tool in one of the usual directories, nil when none has.
func hostRootPrefix(tool string, fileExists func(string) bool, hostRoots []string) []string {
	for _, root := range hostRoots {
		for _, dir := range []string{"usr/sbin", "sbin", "usr/bin", "bin"} {
			if fileExists(filepath.Join(root, dir, tool)) {
				return []string{"chroot", root, tool}
			}
		}
	}
	return nil
}

// hostRoots are the places where the host's root file system may be
// mounted when the collector runs in a container.
var hostRoots = []string{"/hostfs"}

func fileExists(path string) bool {
	st, err := os.Stat(path)
	return err == nil && !st.IsDir()
}

// zpoolSources returns the A-section zpool commands. Cmd is the plain
// "zpool ..." command in every environment; the prefix needed to reach the
// binary only appears in Args.
func zpoolSources(prefix []string) []Source {
	sources := make([]Source, 0, len(zpoolCmds))
	for _, args := range zpoolCmds {
		full := make([]string, 0, len(prefix)+len(args))
		full = append(full, prefix...)
		full = append(full, args...)
		sources = append(sources, Source{
			Cmd:     "zpool " + strings.Join(args, " "),
			Section: "A",
			Type:    "exec",
			Args:    full,
			Timeout: zfsCmdTimeout,
		})
	}
	return sources
}

// refreshZFS re-discovers the imported pools and their kstat files. Called
// with the rest of the dynamic state at the start of every A section.
func (c *Collector) refreshZFS() {
	c.zfsPools = discoverZFSPools()
	c.zfsBFiles, c.zfsAFiles = discoverZFSKstatFiles(zfsKstatDir, c.zfsPools)
}

// collectZFSASection collects the A-section ZFS data: the larger kstat
// files and the zpool commands. It does nothing when no pool is imported.
func (c *Collector) collectZFSASection(seq int64) {
	if len(c.zfsPools) == 0 {
		return
	}
	for _, path := range c.zfsAFiles {
		c.collectSource(fileSource("A", path), seq)
	}
	prefix := zpoolPrefix(exec.LookPath, fileExists, hostRoots)
	c.collectGuarded(zpoolSources(prefix), seq, zfsSlowFailure)
}

// zfsBSources returns the B-section ZFS kstat files found by the last
// discovery.
func zfsBSources(paths []string) []Source {
	sources := make([]Source, 0, len(paths))
	for _, path := range paths {
		sources = append(sources, fileSource("B", path))
	}
	return sources
}
