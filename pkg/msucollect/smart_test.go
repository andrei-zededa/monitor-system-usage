package msucollect

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

// fakeSysBlock builds a /sys/block look-alike: one directory per device
// with the given attribute files in it.
func fakeSysBlock(t *testing.T, devices map[string]map[string]string) string {
	t.Helper()
	root := t.TempDir()
	for name, attrs := range devices {
		dir := filepath.Join(root, name)
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		for attr, value := range attrs {
			if err := os.WriteFile(filepath.Join(dir, attr), []byte(value+"\n"), 0o644); err != nil {
				t.Fatal(err)
			}
		}
	}
	return root
}

func TestDiscoverSMARTDisks(t *testing.T) {
	disk := map[string]string{"size": "1953525168", "hidden": "0"}
	root := fakeSysBlock(t, map[string]map[string]string{
		"sdb":     disk,
		"sda":     disk,
		"nvme0n1": disk,
		// A kernel that predates the "hidden" attribute.
		"sdc": {"size": "500118192"},
		// The per-path device of a multipath NVMe namespace: no device node.
		"nvme1c1n1": {"size": "1953525168", "hidden": "1"},
		// A card reader without a card.
		"sdd": {"size": "0", "hidden": "0"},
		// Nothing smartctl can talk to.
		"loop0":   {"size": "0", "hidden": "0"},
		"dm-0":    disk,
		"md0":     disk,
		"zd0":     disk,
		"zram0":   disk,
		"sr0":     disk,
		"mmcblk0": disk,
		"vda":     disk,
	})
	want := []string{"nvme0n1", "sda", "sdb", "sdc"}
	if got := discoverSMARTDisks(root); !reflect.DeepEqual(got, want) {
		t.Errorf("disks = %v, want %v", got, want)
	}
	if got := discoverSMARTDisks(filepath.Join(t.TempDir(), "missing")); got != nil {
		t.Errorf("missing directory: got %v, want nil", got)
	}
}

// fakeSysBlockLinks builds a /sys/block whose entries are symbolic links
// into a device tree, as in the real one. devices maps the name of a block
// device to the path of its directory below /sys/devices.
func fakeSysBlockLinks(t *testing.T, devices map[string]string) string {
	t.Helper()
	root := t.TempDir()
	sysBlock := filepath.Join(root, "block")
	if err := os.MkdirAll(sysBlock, 0o755); err != nil {
		t.Fatal(err)
	}
	for name, path := range devices {
		rel := filepath.Join("devices", filepath.FromSlash(path))
		dir := filepath.Join(root, rel)
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		for attr, value := range map[string]string{"size": "1953525168", "hidden": "0"} {
			if err := os.WriteFile(filepath.Join(dir, attr), []byte(value+"\n"), 0o644); err != nil {
				t.Fatal(err)
			}
		}
		if err := os.Symlink(filepath.Join("..", rel), filepath.Join(sysBlock, name)); err != nil {
			t.Fatal(err)
		}
	}
	return sysBlock
}

// An iSCSI LUN is a volume served over the network: on an EVE-K node every
// attached Longhorn volume is one.
func TestDiscoverSMARTDisksSkipsISCSI(t *testing.T) {
	sysBlock := fakeSysBlockLinks(t, map[string]string{
		// SAS behind an HBA, SATA, USB, NVMe.
		"sda":     "pci0000:00/0000:00:01.1/0000:01:00.0/host0/port-0:0/end_device-0:0/target0:0:0/0:0:0:0/block/sda",
		"sdb":     "pci0000:00/0000:00:1f.2/ata1/host1/target1:0:0/1:0:0:0/block/sdb",
		"sdc":     "pci0000:00/0000:00:14.0/usb2/2-1/2-1:1.0/host2/target2:0:0/2:0:0:0/block/sdc",
		"nvme0n1": "pci0000:c0/0000:c0:03.3/0000:c3:00.0/nvme/nvme0/nvme0n1",
		// iSCSI: the software initiator (a Longhorn volume) and an HBA.
		"sdd": "platform/host6/session1/target6:0:0/6:0:0:1/block/sdd",
		"sde": "pci0000:00/0000:00:03.0/0000:05:00.0/host7/session12/target7:0:0/7:0:0:0/block/sde",
		// A "session" that is not the parent of a target is something else.
		"sdf": "platform/session1/host8/target8:0:0/8:0:0:0/block/sdf",
		"sdg": "platform/host9/sessions/target9:0:0/9:0:0:0/block/sdg",
	})
	want := []string{"nvme0n1", "sda", "sdb", "sdc", "sdf", "sdg"}
	if got := discoverSMARTDisks(sysBlock); !reflect.DeepEqual(got, want) {
		t.Errorf("disks = %v, want %v (sdd and sde are iSCSI LUNs)", got, want)
	}
	for name, want := range map[string]bool{"sdd": true, "sde": true, "sda": false, "nvme0n1": false, "missing": false} {
		if got := isISCSIDisk(sysBlock, name); got != want {
			t.Errorf("isISCSIDisk(%q) = %v, want %v", name, got, want)
		}
	}
}

func TestSmartctlPrefix(t *testing.T) {
	has := func(paths ...string) func(string) bool {
		return func(p string) bool {
			for _, x := range paths {
				if x == p {
					return true
				}
			}
			return false
		}
	}
	roots := []string{"/hostfs"}
	tests := []struct {
		name   string
		inPath []string
		files  []string
		want   []string
	}{
		{"smartctl in PATH", []string{"smartctl"}, []string{"/hostfs/usr/sbin/smartctl"}, []string{"smartctl"}},
		{"only in the host root", []string{"eve"}, []string{"/hostfs/usr/sbin/smartctl"}, []string{"chroot", "/hostfs", "smartctl"}},
		{"nothing", []string{"eve"}, nil, []string{"smartctl"}},
	}
	for _, tc := range tests {
		got := smartctlPrefix(fakeLookPath(tc.inPath...), has(tc.files...), roots)
		if !reflect.DeepEqual(got, tc.want) {
			t.Errorf("%s: smartctlPrefix = %v, want %v", tc.name, got, tc.want)
		}
	}
}

func TestSmartctlCmd(t *testing.T) {
	prefix := []string{"chroot", "/hostfs", "smartctl"}
	cmd, args := smartctlCmd(prefix, "nvme0n1")
	if want := "smartctl -x /dev/nvme0n1"; cmd != want {
		t.Errorf("cmd = %q, want %q (no access prefix, no guard)", cmd, want)
	}
	want := []string{"chroot", "/hostfs", "smartctl", "-n", "standby", "-x", "/dev/nvme0n1"}
	if !reflect.DeepEqual(args, want) {
		t.Errorf("args = %v, want %v", args, want)
	}
	// The prefix is shared by the commands of all disks and must come out
	// of this unchanged.
	if _, again := smartctlCmd(prefix, "sda"); again[len(again)-1] != "/dev/sda" || args[len(args)-1] != "/dev/nvme0n1" {
		t.Errorf("commands of two disks share their arguments: %v / %v", args, again)
	}
	if smartKillGrace <= time.Second {
		t.Errorf("smartKillGrace (%s) must be longer than the WaitDelay of runCmdOutput (1s)", smartKillGrace)
	}
}

// testSmartQueries returns a smartQueries with limits short enough for a
// test. It runs real commands unless run is replaced.
func testSmartQueries(timeout, grace, backoff time.Duration) *smartQueries {
	q := newSmartQueries()
	q.timeout, q.grace, q.backoff = timeout, grace, backoff
	return q
}

// A non-zero exit status of smartctl comes with a report more often than
// not, and what smartctl has to say about a failure is on stdout as well.
func TestSmartQueryKeepsOutputOfFailedCommand(t *testing.T) {
	q := testSmartQueries(time.Minute, time.Second, time.Minute)

	out, errMsg, timedOut := q.query("sda", []string{"sh", "-c", "echo SMART report; exit 64"})
	if out != "SMART report" || errMsg != "exit status 64" || timedOut {
		t.Errorf("exit 64: out=%q err=%q timedOut=%v, want the report with \"exit status 64\"", out, errMsg, timedOut)
	}
	// Not a time-out: the disk is queried again right away.
	out, errMsg, _ = q.query("sda", []string{"sh", "-c", "echo fine"})
	if out != "fine" || errMsg != "" {
		t.Errorf("after a failure: out=%q err=%q, want the disk to be queried again", out, errMsg)
	}

	_, errMsg, timedOut = q.query("sda", []string{"/nonexistent/msu-test-smartctl"})
	if errMsg == "" || timedOut {
		t.Errorf("missing binary: err=%q timedOut=%v, want an error that is not a time-out", errMsg, timedOut)
	}
}

func TestSmartQueryBacksOffAfterTimeout(t *testing.T) {
	q := testSmartQueries(150*time.Millisecond, 3*time.Second, 400*time.Millisecond)

	start := time.Now()
	_, errMsg, timedOut := q.query("sda", []string{"sleep", "30"})
	if !timedOut || !strings.HasPrefix(errMsg, "timed out after ") {
		t.Fatalf("slow disk: err=%q timedOut=%v, want a time-out", errMsg, timedOut)
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Errorf("slow disk: returned after %s, the command was not killed", elapsed)
	}

	// Within the back-off the disk is not touched ...
	out, errMsg, timedOut := q.query("sda", []string{"sh", "-c", "echo must-not-run"})
	if out != "" || !strings.HasPrefix(errMsg, "skipped: ") || timedOut {
		t.Errorf("in back-off: out=%q err=%q timedOut=%v, want a skip", out, errMsg, timedOut)
	}
	// ... which does not hold back any other disk ...
	if out, errMsg, _ := q.query("sdb", []string{"sh", "-c", "echo other"}); out != "other" || errMsg != "" {
		t.Errorf("other disk: out=%q err=%q, want it to be queried", out, errMsg)
	}
	// ... and after it the disk is tried again.
	time.Sleep(q.backoff + 50*time.Millisecond)
	if out, errMsg, _ := q.query("sda", []string{"sh", "-c", "echo back"}); out != "back" || errMsg != "" {
		t.Errorf("after back-off: out=%q err=%q, want the disk to be queried again", out, errMsg)
	}
}

// A smartctl waiting in the kernel for a disk that does not answer cannot
// be killed. The loop must stop waiting for it, and must not start another
// one for the same disk while it is there.
func TestSmartQueryGivesUpOnUnkillableCommand(t *testing.T) {
	q := testSmartQueries(50*time.Millisecond, 50*time.Millisecond, 0)
	release := make(chan struct{})
	started := 0
	q.run = func(args []string, timeout time.Duration) (string, error) {
		started++
		<-release // far beyond timeout: the kill has no effect
		return "", fmt.Errorf("%w after %s", errTimedOut, timeout)
	}

	start := time.Now()
	_, errMsg, timedOut := q.query("sda", []string{"smartctl"})
	if !timedOut || !strings.Contains(errMsg, "still running") {
		t.Fatalf("stuck: err=%q timedOut=%v, want a time-out that says the command is still running", errMsg, timedOut)
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Errorf("stuck: gave up after %s, want about %s", elapsed, q.timeout+q.grace)
	}

	// No back-off in this test: only the command that is still there keeps
	// the next one from being started.
	_, errMsg, timedOut = q.query("sda", []string{"smartctl"})
	if !strings.Contains(errMsg, "has not returned") || timedOut {
		t.Errorf("while stuck: err=%q timedOut=%v, want a skip", errMsg, timedOut)
	}

	close(release)
	deadline := time.Now().Add(5 * time.Second)
	for {
		q.mu.Lock()
		pending := q.pending["sda"]
		q.mu.Unlock()
		if !pending {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the disk is still marked as busy after its command returned")
		}
		time.Sleep(5 * time.Millisecond)
	}
	if started != 1 {
		t.Errorf("%d commands started while the first was stuck, want 1", started)
	}
	q.run = func([]string, time.Duration) (string, error) { return "report", nil }
	if out, errMsg, _ := q.query("sda", []string{"smartctl"}); out != "report" || errMsg != "" {
		t.Errorf("after the stuck command returned: out=%q err=%q, want the disk to be queried again", out, errMsg)
	}
}

func TestCollectSMART(t *testing.T) {
	c, w, p := newTestCollector(t)
	if err := c.WriteHeader(); err != nil {
		t.Fatal(err)
	}
	c.smartDisks = []string{"nvme0n1", "sda", "sdb", "sdc"}
	c.smart.backoff = time.Minute
	var ran [][]string
	c.smart.run = func(args []string, timeout time.Duration) (string, error) {
		ran = append(ran, args)
		switch args[len(args)-1] {
		case "/dev/sda": // has entries in its error log
			return "report of sda", errors.New("exit status 64")
		case "/dev/sdb": // does not answer
			return "", fmt.Errorf("%w after %s", errTimedOut, timeout)
		}
		return "report of " + strings.TrimPrefix(args[len(args)-1], "/dev/"), nil
	}

	c.collectSMART(3)
	c.collectSMART(6)
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}

	type sample struct {
		seq           int64
		cmd, out, err string
	}
	skippedSDB := "skipped: smartctl timed out on this disk, next attempt after "
	want := []sample{
		{3, "smartctl -x /dev/nvme0n1", "report of nvme0n1", ""},
		{3, "smartctl -x /dev/sda", "report of sda", "exit status 64"},
		{3, "smartctl -x /dev/sdb", "", "timed out after 10s"},
		// Not queried after the time-out, but present ...
		{3, "smartctl -x /dev/sdc", "", `skipped: "smartctl -x /dev/sdb" timed out`},
		{6, "smartctl -x /dev/nvme0n1", "report of nvme0n1", ""},
		{6, "smartctl -x /dev/sda", "report of sda", "exit status 64"},
		{6, "smartctl -x /dev/sdb", "", skippedSDB},
		// ... and queried in the next A section, when sdb is left alone.
		{6, "smartctl -x /dev/sdc", "report of sdc", ""},
	}
	_, samples := readSegment(t, p)
	if len(samples) != len(want) {
		t.Fatalf("%d samples, want %d (one per disk and A section)", len(samples), len(want))
	}
	for i, s := range samples {
		wantErr := want[i].err
		errOK := s.Err == wantErr
		if wantErr == skippedSDB {
			errOK = strings.HasPrefix(s.Err, wantErr)
		}
		if s.Section != "A" || s.NS != "" || s.Seq != want[i].seq || s.Cmd != want[i].cmd || s.Out != want[i].out || !errOK {
			t.Errorf("sample %d = %s/seq %d %q out=%q err=%q\nwant       A/seq %d %q out=%q err=%q",
				i, s.Section, s.Seq, s.Cmd, s.Out, s.Err, want[i].seq, want[i].cmd, want[i].out, wantErr)
		}
	}

	// 3 commands in the first pass (sdc skipped), 3 in the second (sdb
	// skipped), each run as the prefix, the guard, the report, the device.
	if len(ran) != 6 {
		t.Fatalf("%d smartctl commands run, want 6: %v", len(ran), ran)
	}
	for _, args := range ran {
		n := len(args)
		if n < 5 || !reflect.DeepEqual(args[n-4:n-1], []string{"-n", "standby", "-x"}) ||
			!strings.HasPrefix(args[n-1], "/dev/") || args[n-5] != "smartctl" {
			t.Errorf("ran %v, want ... smartctl -n standby -x /dev/<disk>", args)
		}
	}
}

func TestSMARTNothingCollectedWithoutDisks(t *testing.T) {
	c, w, p := newTestCollector(t)
	if err := c.WriteHeader(); err != nil {
		t.Fatal(err)
	}
	c.smartDisks = nil
	c.smart.run = func(args []string, _ time.Duration) (string, error) {
		t.Errorf("ran %v without a disk", args)
		return "", nil
	}
	c.collectSMART(1)
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	if _, samples := readSegment(t, p); len(samples) != 0 {
		t.Errorf("%d samples written without a disk, want 0", len(samples))
	}
}

// TestSMARTLive shows what is collected on a real system. It needs
// smartctl and the right to open the disks, i.e. root:
//
//	CGO_ENABLED=0 go test -c -o msucollect.test ./pkg/msucollect
//	# copy msucollect.test to the node (on EVE-OS: into the debug container)
//	MSU_SMART_LIVE=1 ./msucollect.test -test.run TestSMARTLive -test.v
func TestSMARTLive(t *testing.T) {
	if os.Getenv("MSU_SMART_LIVE") == "" {
		t.Skip("set MSU_SMART_LIVE=1 on a system with smartctl, as root")
	}
	disks := discoverSMARTDisks(sysBlockDir)
	if len(disks) == 0 {
		t.Fatalf("no disk found under %s", sysBlockDir)
	}
	t.Logf("disks: %v", disks)
	prefix := smartctlPrefix(exec.LookPath, fileExists, hostRoots)
	t.Logf("smartctl is run as: %s", strings.Join(prefix, " "))
	q := newSmartQueries()
	for _, disk := range disks {
		cmd, args := smartctlCmd(prefix, disk)
		start := time.Now()
		out, errMsg, _ := q.query(disk, args)
		elapsed := time.Since(start).Round(time.Millisecond)
		// A report without the SMART data section is no report, whatever
		// the exit status.
		if !strings.Contains(out, "=== START OF") {
			t.Errorf("%s: no report after %s: err=%q\n%s", cmd, elapsed, errMsg, out)
			continue
		}
		t.Logf("[A] %-28s %7s %6d bytes %4d lines err=%q\n%s",
			cmd, elapsed, len(out), strings.Count(out, "\n")+1, errMsg, out)
	}
}
