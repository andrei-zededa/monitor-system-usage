package msucollect

import (
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// fakeProc builds a /proc look-alike for the discovery tests.
type fakeProc struct {
	t    *testing.T
	root string
}

func newFakeProc(t *testing.T) *fakeProc {
	t.Helper()
	return &fakeProc{t: t, root: t.TempDir()}
}

func (f *fakeProc) write(rel, content string) {
	f.t.Helper()
	p := filepath.Join(f.root, rel)
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		f.t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
		f.t.Fatal(err)
	}
}

// proc adds a process with the given comm. nsPIDs are its PIDs in nested PID
// namespaces, outermost first (none for a process in the host namespace);
// start is its start time in clock ticks.
func (f *fakeProc) proc(pid int, comm string, start uint64, nsPIDs ...int) {
	f.t.Helper()
	dir := fmt.Sprint(pid)
	f.write(filepath.Join(dir, "comm"), comm+"\n")

	ns := fmt.Sprint(pid)
	for _, n := range nsPIDs {
		ns += fmt.Sprintf("\t%d", n)
	}
	f.write(filepath.Join(dir, "status"),
		"Name:\t"+comm+"\nTgid:\t"+dir+"\nNSpid:\t"+ns+"\nThreads:\t1\n")

	// Field 2 (comm) deliberately holds spaces and parentheses, as real
	// thread names such as "CPU 0/KVM" or "(sd-pam)" do.
	fields := make([]string, 52-2)
	for i := range fields {
		fields[i] = "0"
	}
	fields[0] = "S"
	fields[22-3] = fmt.Sprint(start)
	f.write(filepath.Join(dir, "stat"),
		fmt.Sprintf("%d (%s) x) %s\n", pid, comm, strings.Join(fields, " ")))
}

func qemuPIDs(qs []qemuProc) []int {
	var pids []int
	for _, q := range qs {
		pids = append(pids, q.PID)
	}
	return pids
}

func TestIsQEMUComm(t *testing.T) {
	for comm, want := range map[string]bool{
		"qemu-system-x86": true, // qemu-system-x86_64, cut to 15 characters
		"qemu-system-aar": true, // qemu-system-aarch64
		"qemu-kvm":        true, // KubeVirt / EVE-K: /usr/libexec/qemu-kvm
		".qemu-system-x8": true, // NixOS wrapper around qemu-system-x86_64
		"qemu-kvm-helper": false,
		"qemu-img":        false,
		"qemu-ga":         false,
		"virtqemud":       false,
		"vhost-89708":     false,
		"kvm-pit/71":      false,
		"":                false,
	} {
		if got := isQEMUComm(comm); got != want {
			t.Errorf("isQEMUComm(%q) = %v, want %v", comm, got, want)
		}
	}
}

func TestCommHasNumber(t *testing.T) {
	tests := []struct {
		comm string
		n    int
		want bool
	}{
		{"vhost-5756", 5756, true},
		{"kvm-pit/5756", 5756, true},
		{"kvm-nx-lpage-recovery-5756", 5756, true},
		{"vhost-5756", 575, false}, // prefix of a longer number
		{"vhost-5756", 756, false}, // suffix of a longer number
		{"vhost-15756", 5756, false},
		{"vhost-57560", 5756, false},
		{"kworker/71:0", 71, true},
		{"kworker/171:0", 71, false},
		{"a71b71", 71, true},
		{"x711 y71", 71, true}, // a later occurrence is the complete one
		{"qemu-kvm", 71, false},
		{"", 1, false},
	}
	for _, tc := range tests {
		if got := commHasNumber(tc.comm, tc.n); got != tc.want {
			t.Errorf("commHasNumber(%q, %d) = %v, want %v", tc.comm, tc.n, got, tc.want)
		}
	}
}

func TestDiscoverQEMUIn(t *testing.T) {
	f := newFakeProc(t)
	f.proc(89708, "qemu-system-x86", 1000) // comm truncated to 15 chars by the kernel
	f.proc(4242, "qemu-system-aar", 900)
	f.proc(1, "init", 1)
	f.proc(77, "vhost-89708", 1010)
	f.write("300/placeholder", "")           // no comm file (process exited)
	f.write("sys/comm", "qemu-system-x86\n") // not a PID directory
	f.write("uptime", "1 1\n")

	got := discoverQEMUIn(f.root)
	want := []qemuProc{
		{PID: 4242},
		{PID: 89708, KThreads: []int{77}},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("discoverQEMUIn = %+v, want %+v", got, want)
	}
	if got := discoverQEMUIn(filepath.Join(f.root, "missing")); got != nil {
		t.Fatalf("missing root: got %+v, want nil", got)
	}
}

// EVE-OS with the KVM hypervisor: QEMU is /usr/lib/xen/bin/qemu-system-x86_64
// started from the xen-tools container, which shares the host PID namespace.
// Every per-VM kernel thread carries the PID the collector sees.
func TestDiscoverQEMUInEVEKVM(t *testing.T) {
	f := newFakeProc(t)
	f.proc(1, "init", 1)
	f.proc(2, "kthreadd", 1)
	f.proc(575, "qemu-system-x86", 5000) // its PID is a prefix of the next one's
	f.proc(580, "vhost-575", 5010)
	f.proc(581, "kvm-pit/575", 5011)
	f.proc(5756, "qemu-system-x86", 9000)
	f.proc(5781, "vhost-5756", 9020)
	f.proc(5782, "vhost-5756", 9020)
	f.proc(5790, "kvm-pit/5756", 9021)
	f.proc(5791, "kvm-nx-lpage-re", 9022) // name cut before the PID: cannot be attributed
	f.proc(60, "kworker/5:0", 3)
	f.proc(61, "kworker/57:1", 3)
	f.proc(62, "ksoftirqd/75", 3)
	f.proc(6000, "containerd-shim", 9500)

	got := discoverQEMUIn(f.root)
	want := []qemuProc{
		{PID: 575, KThreads: []int{580, 581}},
		{PID: 5756, KThreads: []int{5781, 5782, 5790}},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("discoverQEMUIn = %+v, want %+v", got, want)
	}
}

// EVE-K: QEMU is /usr/libexec/qemu-kvm inside a KubeVirt virt-launcher pod,
// i.e. in a nested PID namespace. The values are those of a 17.0.0-lts-k node
// (kernel 6.12): the vhost workers are threads of the QEMU process there, and
// the one kernel thread with its own PID, kvm-pit, is named after the PID
// QEMU has inside the pod.
func TestDiscoverQEMUInEVEK(t *testing.T) {
	f := newFakeProc(t)
	f.proc(1, "init", 1)
	f.proc(2, "kthreadd", 1)
	f.proc(3558, "virt-launcher", 307000, 14)
	f.proc(3600, "virtqemud", 307100, 40)
	f.proc(3752, "qemu-kvm", 307348, 71)
	f.proc(3795, "kvm-pit/71", 307378)
	// Per-CPU kernel threads of CPU 71 must not be taken for the VM's.
	f.proc(500, "kworker/71:0", 20)
	f.proc(501, "ksoftirqd/71", 20)
	f.proc(502, "migration/71", 20)
	f.proc(71, "systemd-journal", 50) // the host process that happens to have PID 71

	got := discoverQEMUIn(f.root)
	want := []qemuProc{{PID: 3752, KThreads: []int{3795}}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("discoverQEMUIn = %+v, want %+v", got, want)
	}
}

// Two pods whose QEMU has the same PID inside the pod: each kvm-pit thread
// goes to the QEMU process that was started last before it.
func TestDiscoverQEMUInSameNamespacedPID(t *testing.T) {
	f := newFakeProc(t)
	f.proc(2584, "qemu-kvm", 159523, 74)
	f.proc(2632, "kvm-pit/74", 159555)
	f.proc(9000, "qemu-kvm", 400000, 74)
	f.proc(9040, "kvm-pit/74", 400030)
	// A host-namespace QEMU whose own PID is also 74 competes for the same
	// name; it was started before either thread existed.
	f.proc(74, "qemu-system-x86", 100)
	f.proc(80, "kvm-pit/74", 130)
	// Started before every candidate: nobody to give it to.
	f.proc(50, "kvm-pit/74", 10)

	got := discoverQEMUIn(f.root)
	want := []qemuProc{
		{PID: 74, KThreads: []int{80}},
		{PID: 2584, KThreads: []int{2632}},
		{PID: 9000, KThreads: []int{9040}},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("discoverQEMUIn = %+v, want %+v", got, want)
	}
}

func TestInnermostNSPID(t *testing.T) {
	f := newFakeProc(t)
	f.proc(100, "host", 1)
	f.proc(200, "pod", 1, 7)
	f.proc(300, "nested", 1, 12, 3)
	f.write("400/status", "Name:\told-kernel\nTgid:\t400\n") // no NSpid line

	for pid, want := range map[int]int{100: 100, 200: 7, 300: 3, 400: 0, 999: 0} {
		if got := innermostNSPID(f.root, pid); got != want {
			t.Errorf("innermostNSPID(%d) = %d, want %d", pid, got, want)
		}
	}
}

func TestProcStartTime(t *testing.T) {
	f := newFakeProc(t)
	f.proc(10, "CPU 0/KVM", 123456)
	if got, ok := procStartTime(f.root, 10); !ok || got != 123456 {
		t.Errorf("procStartTime = %d, %v, want 123456, true", got, ok)
	}
	if _, ok := procStartTime(f.root, 11); ok {
		t.Errorf("procStartTime of a missing process succeeded")
	}
	f.write("12/stat", "12 (short) S 1 2\n")
	if _, ok := procStartTime(f.root, 12); ok {
		t.Errorf("procStartTime of a truncated stat succeeded")
	}
}

func TestQEMUSourcesUseDiscoveredKernelThreads(t *testing.T) {
	// PID 1 always exists; its task directory provides the in-process part.
	sources := qemuSources(qemuProc{PID: 1, KThreads: []int{4242, 4243}})
	var cmds []string
	for _, s := range sources {
		if s.Section != "B" || s.Type != "file" {
			t.Errorf("%q: section/type = %s/%s, want B/file", s.Cmd, s.Section, s.Type)
		}
		cmds = append(cmds, s.Cmd)
	}
	joined := strings.Join(cmds, "\n")
	for _, want := range []string{
		"cat /proc/1/stat", "cat /proc/1/schedstat", "cat /proc/1/io", "cat /proc/1/task/1/stat", "cat /proc/1/task/1/comm",
		"cat /proc/4242/stat", "cat /proc/4242/comm", "cat /proc/4243/stat", "cat /proc/4243/comm",
	} {
		if !strings.Contains(joined+"\n", want+"\n") {
			t.Errorf("sources lack %q; got:\n%s", want, joined)
		}
	}
}

// TestQEMULive prints what the discovery finds on the machine it runs on:
//
//	CGO_ENABLED=0 go test -c -o msucollect.test ./pkg/msucollect
//	MSU_QEMU_LIVE=1 ./msucollect.test -test.run TestQEMULive -test.v
func TestQEMULive(t *testing.T) {
	if os.Getenv("MSU_QEMU_LIVE") == "" {
		t.Skip("set MSU_QEMU_LIVE=1 on a machine that runs QEMU virtual machines")
	}
	comm := func(path string) string {
		b, _ := os.ReadFile(path)
		return strings.TrimSpace(string(b))
	}
	qemus := discoverQEMUIn("/proc")
	if len(qemus) == 0 {
		t.Fatal("no QEMU process found")
	}
	for _, q := range qemus {
		t.Logf("QEMU pid %d comm %q, pid in its own namespace %d, %d sources per B section",
			q.PID, comm(fmt.Sprintf("/proc/%d/comm", q.PID)), innermostNSPID("/proc", q.PID), len(qemuSources(q)))
		for _, tid := range discoverQEMUThreads(q.PID) {
			t.Logf("    thread %d %q", tid, comm(fmt.Sprintf("/proc/%d/task/%d/comm", q.PID, tid)))
		}
		for _, k := range q.KThreads {
			t.Logf("    kernel thread %d %q", k, comm(fmt.Sprintf("/proc/%d/comm", k)))
		}
	}
}
