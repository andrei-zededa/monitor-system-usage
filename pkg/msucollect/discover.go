package msucollect

import (
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

// discoverInterfaces returns interface names from /sys/class/net/.
func discoverInterfaces() []string {
	return discoverInterfacesIn("")
}

// discoverInterfacesIn returns interface names, optionally inside a network namespace.
func discoverInterfacesIn(ns string) []string {
	var entries []os.DirEntry
	var err error

	if ns == "" {
		entries, err = os.ReadDir("/sys/class/net")
	} else {
		// Use ip netns exec to list interfaces in a namespace.
		out, cmdErr := runCmdInNS(ns, []string{"ls", "/sys/class/net"})
		if cmdErr != nil {
			return nil
		}
		var names []string
		for _, name := range strings.Fields(out) {
			if name != "" && name != "." && name != ".." {
				names = append(names, name)
			}
		}
		return names
	}

	if err != nil {
		return nil
	}

	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	return names
}

// discoverCgroupPaths finds cgroup stat files based on cgroup version.
// For v1: finds cpu.stat under /sys/fs/cgroup/cpu/ and memory.stat under /sys/fs/cgroup/memory/
// For v2: finds cpu.stat, memory.stat, memory.current, io.stat under /sys/fs/cgroup/
func discoverCgroupPaths(cgroupV int) []string {
	var paths []string

	if cgroupV == 2 {
		for _, name := range []string{"cpu.stat", "memory.stat", "memory.current", "io.stat"} {
			paths = append(paths, findFiles("/sys/fs/cgroup", name)...)
		}
	} else {
		paths = append(paths, findFiles("/sys/fs/cgroup/cpu", "cpu.stat")...)
		paths = append(paths, findFiles("/sys/fs/cgroup/memory", "memory.stat")...)
	}

	return paths
}

// findFiles walks a directory tree looking for files with a specific name.
func findFiles(root, name string) []string {
	var result []string
	filepath.WalkDir(root, func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return nil // skip errors
		}
		if !d.IsDir() && d.Name() == name {
			result = append(result, path)
		}
		return nil
	})
	return result
}

// qemuProc is one discovered QEMU process together with the kernel threads
// that belong to it.
type qemuProc struct {
	PID      int   // PID as seen by the collector
	KThreads []int // PIDs of the associated kernel threads, sorted
}

// isQEMUComm reports whether comm, the kernel's 15-character task name, is
// that of a QEMU system emulator:
//
//   - "qemu-system-x86", "qemu-system-aar", ...: qemu-system-<arch>, cut to 15
//     characters by the kernel, so an exact name match would never find it.
//     This is what EVE-OS with the KVM hypervisor runs
//     (/usr/lib/xen/bin/qemu-system-x86_64).
//   - "qemu-kvm": the name the same binary has on RHEL-family systems.
//     KubeVirt's virt-launcher, and therefore EVE-K, runs
//     /usr/libexec/qemu-kvm.
//   - ".qemu-system-x8": qemu-system-<arch> behind a NixOS wrapper
//     (.qemu-system-x86_64-wrapped).
func isQEMUComm(comm string) bool {
	comm = strings.TrimPrefix(comm, ".")
	return strings.HasPrefix(comm, "qemu-system") || comm == "qemu-kvm"
}

// procEntry is a process (thread group leader) listed at the top of /proc.
type procEntry struct {
	pid  int
	comm string
}

// scanProcComms lists every process under procRoot with its comm, sorted by
// PID. Only thread group leaders appear at the top level of /proc, so threads
// are not reported.
func scanProcComms(procRoot string) []procEntry {
	dirs, err := os.ReadDir(procRoot)
	if err != nil {
		return nil
	}
	var entries []procEntry
	for _, d := range dirs {
		if !d.IsDir() {
			continue
		}
		pid, err := strconv.Atoi(d.Name())
		if err != nil {
			continue
		}
		comm, err := os.ReadFile(filepath.Join(procRoot, d.Name(), "comm"))
		if err != nil {
			continue
		}
		entries = append(entries, procEntry{pid: pid, comm: strings.TrimSpace(string(comm))})
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].pid < entries[j].pid })
	return entries
}

// innermostNSPID returns the PID the process has in its own (innermost) PID
// namespace, read from the NSpid line of /proc/<pid>/status. It is equal to
// pid for a process that is not in a nested PID namespace, and 0 when it
// cannot be determined.
func innermostNSPID(procRoot string, pid int) int {
	data, err := os.ReadFile(filepath.Join(procRoot, strconv.Itoa(pid), "status"))
	if err != nil {
		return 0
	}
	for _, line := range strings.Split(string(data), "\n") {
		if rest, ok := strings.CutPrefix(line, "NSpid:"); ok {
			fields := strings.Fields(rest)
			if len(fields) == 0 {
				return 0
			}
			n, err := strconv.Atoi(fields[len(fields)-1])
			if err != nil {
				return 0
			}
			return n
		}
	}
	return 0
}

// procStartTime returns the start time of a process in clock ticks since
// boot (field 22 of /proc/<pid>/stat), and false when it cannot be read.
func procStartTime(procRoot string, pid int) (uint64, bool) {
	data, err := os.ReadFile(filepath.Join(procRoot, strconv.Itoa(pid), "stat"))
	if err != nil {
		return 0, false
	}
	// comm is in parentheses and may itself contain spaces and parentheses:
	// the fixed fields start after the last ")".
	i := strings.LastIndexByte(string(data), ')')
	if i < 0 {
		return 0, false
	}
	fields := strings.Fields(string(data[i+1:]))
	const startTimeIdx = 22 - 3 // fields[0] is field 3 (state)
	if len(fields) <= startTimeIdx {
		return 0, false
	}
	t, err := strconv.ParseUint(fields[startTimeIdx], 10, 64)
	if err != nil {
		return 0, false
	}
	return t, true
}

// commHasNumber reports whether comm contains n as a complete decimal
// number, i.e. not as part of a longer one: "vhost-5756" has 5756 but not
// 575 or 756.
func commHasNumber(comm string, n int) bool {
	num := strconv.Itoa(n)
	isDigit := func(b byte) bool { return b >= '0' && b <= '9' }
	for from := 0; ; {
		i := strings.Index(comm[from:], num)
		if i < 0 {
			return false
		}
		i += from
		end := i + len(num)
		if (i == 0 || !isDigit(comm[i-1])) && (end == len(comm) || !isDigit(comm[end])) {
			return true
		}
		from = i + 1
	}
}

// kvmPITOwner returns the PID in the name of a "kvm-pit/<pid>" kernel
// thread. KVM names this thread after the PID the VM's process has in its
// own PID namespace, unlike the other per-VM threads, which carry the PID
// seen from the initial namespace.
func kvmPITOwner(comm string) (int, bool) {
	rest, ok := strings.CutPrefix(comm, "kvm-pit/")
	if !ok {
		return 0, false
	}
	n, err := strconv.Atoi(rest)
	if err != nil {
		return 0, false
	}
	return n, true
}

// discoverQEMUIn is discoverQEMUFrom on a fresh scan of procRoot.
func discoverQEMUIn(procRoot string) []qemuProc {
	return discoverQEMUFrom(procRoot, scanProcComms(procRoot))
}

// discoverQEMUFrom finds the QEMU processes among entries, the process list
// of procRoot sorted by PID, and for each of them the kernel threads the
// kernel runs on the VM's behalf as separate processes, such as "vhost-5756"
// or "kvm-pit/5756". (On recent kernels the vhost workers are threads of the
// QEMU process itself and are found in its task directory instead.) Beyond
// the process list it only reads the status and stat files of the few
// processes involved.
//
// A kernel thread belongs to a QEMU process when its name contains that
// process' PID as a complete number. That is the PID seen by the collector,
// except for kvm-pit: its name carries the PID the QEMU process has in its
// own PID namespace. The two are the same when QEMU runs in the host PID
// namespace, as it does on EVE-OS with the KVM hypervisor. On EVE-K QEMU
// runs inside a pod, where it has a small PID (e.g. 71) that the QEMU
// processes of several pods can share, and that as a plain number would
// also match unrelated threads such as "kworker/71:0". So the namespaced
// PID is only looked for in kvm-pit names, and when more than one QEMU
// process could own a thread it goes to the one started most recently
// before the thread was: KVM creates the thread while the VM is set up.
func discoverQEMUFrom(procRoot string, entries []procEntry) []qemuProc {
	var qemus []qemuProc
	for _, e := range entries {
		if isQEMUComm(e.comm) {
			qemus = append(qemus, qemuProc{PID: e.pid})
		}
	}
	if len(qemus) == 0 {
		return nil
	}

	// QEMU processes in a nested PID namespace, by their PID in there.
	nested := make(map[int][]int) // namespaced PID -> indexes into qemus
	for i, q := range qemus {
		if ns := innermostNSPID(procRoot, q.PID); ns != 0 && ns != q.PID {
			nested[ns] = append(nested[ns], i)
		}
	}

	for _, e := range entries {
		if isQEMUComm(e.comm) {
			continue
		}
		var owners []int // indexes into qemus
		for i, q := range qemus {
			if commHasNumber(e.comm, q.PID) {
				owners = append(owners, i)
			}
		}
		if n, ok := kvmPITOwner(e.comm); ok {
			owners = append(owners, nested[n]...)
		}

		owner := -1
		switch len(owners) {
		case 0:
			continue
		case 1:
			owner = owners[0]
		default:
			owner = latestStartedBefore(procRoot, e.pid, owners, qemus)
		}
		if owner >= 0 {
			qemus[owner].KThreads = append(qemus[owner].KThreads, e.pid)
		}
	}
	return qemus
}

// latestStartedBefore picks, among the candidate QEMU processes, the one
// that was started most recently before the process pid was. It returns -1
// when no candidate qualifies.
func latestStartedBefore(procRoot string, pid int, candidates []int, qemus []qemuProc) int {
	threadStart, ok := procStartTime(procRoot, pid)
	if !ok {
		return -1
	}
	best, bestStart := -1, uint64(0)
	for _, i := range candidates {
		start, ok := procStartTime(procRoot, qemus[i].PID)
		if !ok || start > threadStart {
			continue
		}
		if best < 0 || start > bestStart {
			best, bestStart = i, start
		}
	}
	return best
}

// discoverQEMUThreads returns thread IDs for a given QEMU PID.
func discoverQEMUThreads(pid int) []int {
	taskDir := filepath.Join("/proc", strconv.Itoa(pid), "task")
	entries, err := os.ReadDir(taskDir)
	if err != nil {
		return nil
	}
	var tids []int
	for _, e := range entries {
		if tid, err := strconv.Atoi(e.Name()); err == nil {
			tids = append(tids, tid)
		}
	}
	return tids
}

// discoverInterfaceStatFiles returns all files under /sys/class/net/<intf>/statistics/.
func discoverInterfaceStatFiles(intf string) []string {
	dir := filepath.Join("/sys/class/net", intf, "statistics")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	var paths []string
	for _, e := range entries {
		if !e.IsDir() {
			paths = append(paths, filepath.Join(dir, e.Name()))
		}
	}
	return paths
}

// discoverInterfaceQueueFiles returns all files under /sys/class/net/<intf>/queues/.
func discoverInterfaceQueueFiles(intf string) []string {
	root := filepath.Join("/sys/class/net", intf, "queues")
	var paths []string
	filepath.WalkDir(root, func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if !d.IsDir() {
			paths = append(paths, path)
		}
		return nil
	})
	return paths
}

// detectCgroupVersion returns 2 if cgroup v2 is mounted, 1 otherwise.
func detectCgroupVersion() int {
	if _, err := os.Stat("/sys/fs/cgroup/cgroup.controllers"); err == nil {
		return 2
	}
	return 1
}

// getConf runs getconf and returns the integer value.
func getConf(name string) int {
	out, err := runCmd([]string{"getconf", name})
	if err != nil {
		return 0
	}
	val, _ := strconv.Atoi(strings.TrimSpace(out))
	return val
}
