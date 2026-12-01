package msucollect

import (
	"errors"
	"fmt"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

// sysBlockDir is where the kernel lists the block devices.
const sysBlockDir = "/sys/block"

// Limits for the smartctl commands. They send commands to the disk itself,
// and SMART data is wanted most when a disk is failing, which is also when
// it stops answering. See smartQueries.
const (
	// smartCmdTimeout is the limit after which a smartctl command is killed.
	smartCmdTimeout = 10 * time.Second

	// smartKillGrace is how long a killed smartctl is given to go away
	// before the collection loop stops waiting for it. It must be longer
	// than the WaitDelay of runCmdOutput.
	smartKillGrace = 2 * time.Second

	// smartBackoff is how long a disk is left alone after its smartctl
	// timed out.
	smartBackoff = 10 * time.Minute
)

// smartctlReport is what smartctl is asked for, and what follows
// "smartctl" in the recorded cmd: everything the device has. That is
// identity and health verdict, the attributes (wear, reallocated and
// pending sectors, temperature, power cycles, unsafe shutdowns), the error
// and self-test logs and, on ATA disks, the device statistics and the SATA
// link error counters. See -x in smartctl(8) for the list per device type.
var smartctlReport = []string{"-x"}

// smartctlGuard is passed to smartctl ahead of smartctlReport without being
// part of the recorded cmd: a disk that is spun down is reported as such
// (exit status 2) instead of being woken up every A section. Ignored for
// devices without such a power mode, NVMe among them.
var smartctlGuard = []string{"-n", "standby"}

// discoverSMARTDisks returns the names of the disks to query, sorted: the
// SCSI / SATA / SAS / USB ("sd") and NVMe ("nvme") entries of sysBlock,
// i.e. whole disks under the names /proc/diskstats and lsblk use, and the
// kinds of device smartctl can talk to. Everything else in there (loop,
// ram, device-mapper, md, zvols, eMMC, virtio) has no SMART data.
//
// Skipped are the per-path devices of a multipath NVMe namespace, which
// have no device node ("hidden"), devices without a medium, such as an
// empty card reader (size 0), and iSCSI LUNs (see isISCSIDisk).
func discoverSMARTDisks(sysBlock string) []string {
	entries, err := os.ReadDir(sysBlock) // sorted by name
	if err != nil {
		return nil
	}
	var disks []string
	for _, e := range entries {
		name := e.Name()
		if !strings.HasPrefix(name, "sd") && !strings.HasPrefix(name, "nvme") {
			continue
		}
		hidden, _ := readFile(filepath.Join(sysBlock, name, "hidden"))
		size, _ := readFile(filepath.Join(sysBlock, name, "size"))
		if hidden == "1" || size == "0" {
			continue
		}
		if isISCSIDisk(sysBlock, name) {
			continue
		}
		disks = append(disks, name)
	}
	return disks
}

// isISCSIDisk tells whether the sysBlock entry name is an iSCSI LUN. Such
// a device is a volume served over the network and not a disk of this
// machine: what answers smartctl is the iSCSI target, which has no SMART
// data to give. Longhorn attaches every volume this way, so an EVE-K node
// has one "sd" device per attached volume, for which smartctl printed a
// report made of placeholders and "SMART Health Status: OK" (exit status
// 4). The I/O counters of these devices are still in /proc/diskstats.
//
// The entries of /sys/block are symbolic links into the device tree, where
// an iSCSI LUN is found below the session it belongs to:
//
//	/sys/devices/platform/host6/session1/target6:0:0/6:0:0:1/block/sda
//
// That is the doing of the kernel's iSCSI transport class, so it is the
// same for the software initiator and for an iSCSI HBA, and no other
// transport has a "session<N>" between the SCSI host and the target. An
// entry that cannot be resolved is not taken for an iSCSI LUN.
func isISCSIDisk(sysBlock, name string) bool {
	path, err := filepath.EvalSymlinks(filepath.Join(sysBlock, name))
	if err != nil {
		return false
	}
	elems := strings.Split(filepath.ToSlash(path), "/")
	for i := 0; i+1 < len(elems); i++ {
		n, isSession := strings.CutPrefix(elems[i], "session")
		if !isSession || !strings.HasPrefix(elems[i+1], "target") {
			continue
		}
		if _, err := strconv.ParseUint(n, 10, 32); err == nil {
			return true
		}
	}
	return false
}

// smartctlPrefix returns the command prefix that runs smartctl in the
// current environment: "smartctl" when it is in PATH, "chroot <dir>
// smartctl" for the first of hostRoots that has the binary (see
// zpoolPrefix), and the bare name otherwise, so that the "executable file
// not found" error is recorded in the samples like any other failure.
func smartctlPrefix(lookPath func(string) (string, error), fileExists func(string) bool, hostRoots []string) []string {
	if _, err := lookPath("smartctl"); err == nil {
		return []string{"smartctl"}
	}
	if prefix := hostRootPrefix("smartctl", fileExists, hostRoots); prefix != nil {
		return prefix
	}
	return []string{"smartctl"}
}

// smartctlCmd returns the recorded cmd and the argument vector of the
// query of one disk. cmd is the plain "smartctl -x /dev/<disk>" in every
// environment; the prefix needed to reach the binary and smartctlGuard
// only appear in args.
func smartctlCmd(prefix []string, disk string) (cmd string, args []string) {
	dev := "/dev/" + disk
	cmd = "smartctl " + strings.Join(smartctlReport, " ") + " " + dev
	args = append(args, prefix...)
	args = append(args, smartctlGuard...)
	args = append(args, smartctlReport...)
	args = append(args, dev)
	return cmd, args
}

// smartQueries runs the smartctl commands and keeps a disk that does not
// answer from stalling the collection loop over and over.
//
// The time limit alone does not do that. smartctl hands its commands to the
// kernel and waits for them there without being interruptible, not even by
// SIGKILL: when the disk does not answer, the process only goes away once
// the kernel has given up on the command, which takes a minute or more.
// Hence two things are remembered per disk:
//
//   - pending: its smartctl has not returned. The collection loop stopped
//     waiting for it grace after the kill; no other one is started for that
//     disk until it is gone, or they would pile up.
//   - retryAt: its smartctl timed out. The disk is not queried again
//     before that time, so that a disk in trouble costs one time limit
//     every backoff and not one every A section.
type smartQueries struct {
	timeout time.Duration
	grace   time.Duration
	backoff time.Duration

	// run executes a command with a time limit and returns its output even
	// when it failed: runCmdOutput, replaced in tests.
	run func(args []string, timeout time.Duration) (string, error)

	mu      sync.Mutex
	pending map[string]bool
	retryAt map[string]time.Time
}

func newSmartQueries() *smartQueries {
	return &smartQueries{
		timeout: smartCmdTimeout,
		grace:   smartKillGrace,
		backoff: smartBackoff,
		run:     runCmdOutput,
		pending: make(map[string]bool),
		retryAt: make(map[string]time.Time),
	}
}

// query runs args, the smartctl command of disk, and returns its output
// and an error message (empty on success), or just the reason why it was
// not run. timedOut tells that the command ran into the time limit.
//
// The output is returned with the error and not instead of it. The exit
// status of smartctl is a bit mask in which only the lowest two bits (bad
// command line, device could not be opened or is spun down) mean that
// there is no report. The others are set along with one: a command to the
// disk that failed (4), a failing health check (8), attributes at or below
// their threshold now (16) or in the past (32), entries in the error log
// (64) or in the self-test log (128). Dropping the output of a "failed"
// smartctl would drop the reports of exactly the disks that have something
// to report, and smartctl prints its error messages on stdout too.
func (q *smartQueries) query(disk string, args []string) (out, errMsg string, timedOut bool) {
	q.mu.Lock()
	switch {
	case q.pending[disk]:
		errMsg = "skipped: the previous smartctl of this disk has not returned"
	case time.Now().Before(q.retryAt[disk]):
		errMsg = "skipped: smartctl timed out on this disk, next attempt after " +
			q.retryAt[disk].Format(time.RFC3339)
	default:
		q.pending[disk] = true
	}
	q.mu.Unlock()
	if errMsg != "" {
		return "", errMsg, false
	}

	type result struct {
		out string
		err error
	}
	done := make(chan result, 1)
	go func() {
		out, err := q.run(args, q.timeout)
		q.mu.Lock()
		delete(q.pending, disk)
		q.mu.Unlock()
		done <- result{out, err}
	}()

	var res result
	select {
	case res = <-done:
	case <-time.After(q.timeout + q.grace):
		res.err = fmt.Errorf("%w after %s and still running %s after it was killed",
			errTimedOut, q.timeout, q.grace)
	}
	if res.err == nil {
		return res.out, "", false
	}
	if timedOut = errors.Is(res.err, errTimedOut); timedOut {
		q.mu.Lock()
		q.retryAt[disk] = time.Now().Add(q.backoff)
		q.mu.Unlock()
	}
	return res.out, res.err.Error(), timedOut
}

// collectSMART collects the SMART data of every disk found by the last
// discovery, one smartctl and one sample per disk. It does nothing when
// there is no such disk.
//
// Once a smartctl has timed out the remaining disks are not queried in
// this A section, which therefore never waits for more than one time
// limit. They are still written, with an error naming the command that
// timed out, and get their turn in the next A section, when the disk that
// timed out is skipped.
func (c *Collector) collectSMART(seq int64) {
	if len(c.smartDisks) == 0 {
		return
	}
	prefix := smartctlPrefix(exec.LookPath, fileExists, hostRoots)
	skipReason := ""
	for _, disk := range c.smartDisks {
		cmd, args := smartctlCmd(prefix, disk)
		var out, errMsg string
		if skipReason != "" {
			errMsg = skipReason
		} else {
			var timedOut bool
			out, errMsg, timedOut = c.smart.query(disk, args)
			if timedOut {
				skipReason = fmt.Sprintf("skipped: %q timed out", cmd)
			}
		}
		if err := c.writer.WriteSample("A", cmd, "", seq,
			msuformat.NowNanos(), out, errMsg); err != nil {
			log.Printf("warning: failed to write sample for %q: %v", cmd, err)
		}
	}
}
