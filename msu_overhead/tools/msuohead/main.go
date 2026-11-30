// msuohead measures the resource footprint of msu-collect on one node.
//
// It runs a fixed wall-clock schedule (so that several nodes started with the
// same -t0 stay phase-aligned):
//
//	base   msu-collect not running            (system-wide baseline)
//	init   msu-collect started; covers its one-time init section
//	on1    steady state
//	off1   msu-collect SIGSTOPped             (system-wide baseline again)
//	on2 / off2 / ... / on<cycles+1>
//
// msu-collect is started by this tool inside dedicated cgroups, so everything
// it forks (ps, iptables, ethtool, fio, ...) is accounted together with it. A
// 1 Hz sampler records, for the whole schedule: system-wide counters
// (/proc/stat, diskstats, meminfo, vmstat, PSI), the msu-collect process
// (/proc/<pid>/{stat,status,io,smaps_rollup}), its live descendants, the
// cgroup counters and the size of the output files. All of it is written as
// JSON lines; nothing is interpreted here, the analysis happens offline.
//
// msu-collect is left running when the schedule ends.
package main

import (
	"bufio"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

type kid struct {
	Pid   int    `json:"pid"`
	Comm  string `json:"comm"`
	RSSkB int64  `json:"rss_kb"`
}

type sample struct {
	T       int64                        `json:"t"` // unix ns
	Phase   string                       `json:"phase"`
	Stat    []string                     `json:"stat"`
	Disk    []string                     `json:"disk"`
	Mem     map[string]int64             `json:"mem"`
	VM      map[string]int64             `json:"vm"`
	PSI     map[string]string            `json:"psi"`
	Load    string                       `json:"load"`
	Pid     int                          `json:"pid,omitempty"`
	PStat   string                       `json:"pstat,omitempty"`
	PStatus map[string]string            `json:"pstatus,omitempty"`
	PIO     map[string]int64             `json:"pio,omitempty"`
	PSmaps  map[string]int64             `json:"psmaps,omitempty"`
	Kids    []kid                        `json:"kids,omitempty"`
	KidsHWM map[string]int64             `json:"kids_hwm,omitempty"` // peak RSS (kB) per command name, fast poll
	CG      map[string]map[string]string `json:"cg,omitempty"`
	Files   map[string]int64             `json:"files,omitempty"`
	FS      map[string]int64             `json:"fs,omitempty"` // used bytes per statfs path
}

var (
	memKeys = map[string]bool{
		"MemTotal": true, "MemFree": true, "MemAvailable": true, "Buffers": true, "Cached": true,
		"Dirty": true, "Writeback": true, "AnonPages": true, "Mapped": true, "Shmem": true,
		"Slab": true, "SReclaimable": true, "SUnreclaim": true, "KernelStack": true, "PageTables": true,
		"Active(file)": true, "Inactive(file)": true,
	}
	vmKeys = map[string]bool{
		"pgpgin": true, "pgpgout": true, "pgfault": true, "pgmajfault": true, "nr_dirty": true,
		"nr_writeback": true, "nr_dirtied": true, "nr_written": true, "pswpin": true, "pswpout": true,
	}
	statusKeys = map[string]bool{
		"VmPeak": true, "VmSize": true, "VmHWM": true, "VmRSS": true, "RssAnon": true, "RssFile": true,
		"RssShmem": true, "VmData": true, "VmStk": true, "VmExe": true, "VmLib": true, "VmPTE": true,
		"VmSwap": true, "Threads": true, "voluntary_ctxt_switches": true, "nonvoluntary_ctxt_switches": true,
		"State": true,
	}
	cgFiles = []string{
		// v1
		"cpuacct.usage", "cpuacct.usage_user", "cpuacct.usage_sys", "cpuacct.stat",
		"memory.usage_in_bytes", "memory.max_usage_in_bytes", "memory.kmem.usage_in_bytes",
		"memory.kmem.max_usage_in_bytes", "memory.failcnt",
		"blkio.throttle.io_service_bytes", "blkio.throttle.io_serviced",
		"blkio.throttle.io_service_bytes_recursive", "blkio.throttle.io_serviced_recursive",
		"blkio.io_service_bytes_recursive", "blkio.io_serviced_recursive",
		// v2
		"cpu.stat", "memory.current", "memory.peak", "io.stat", "pids.current", "pids.peak",
		// both
		"memory.stat", "cgroup.procs",
	}
	watchFiles = []string{
		"cpuacct.usage", "memory.usage_in_bytes", "memory.max_usage_in_bytes", "memory.failcnt",
		"memory.kmem.usage_in_bytes", "memory.current", "memory.peak",
	}
)

func readSmall(path string) (string, bool) {
	b, err := os.ReadFile(path)
	if err != nil {
		return "", false
	}
	return strings.TrimRight(string(b), "\n"), true
}

// kvFile parses "key value[ unit]" / "key: value[ unit]" files, keeping keys
// accepted by keep (nil keeps everything numeric).
func kvFile(path string, keep map[string]bool) map[string]int64 {
	s, ok := readSmall(path)
	if !ok {
		return nil
	}
	m := map[string]int64{}
	for _, ln := range strings.Split(s, "\n") {
		f := strings.Fields(ln)
		if len(f) < 2 {
			continue
		}
		k := strings.TrimSuffix(f[0], ":")
		if keep != nil && !keep[k] {
			continue
		}
		if v, err := strconv.ParseInt(f[1], 10, 64); err == nil {
			m[k] = v
		}
	}
	return m
}

func statusFile(path string) map[string]string {
	s, ok := readSmall(path)
	if !ok {
		return nil
	}
	m := map[string]string{}
	for _, ln := range strings.Split(s, "\n") {
		i := strings.IndexByte(ln, ':')
		if i < 0 {
			continue
		}
		k := ln[:i]
		if statusKeys[k] {
			m[k] = strings.Join(strings.Fields(ln[i+1:]), " ")
		}
	}
	return m
}

// descendants walks /proc/<pid>/task/*/children (CONFIG_PROC_CHILDREN).
func descendants(pid int, depth int, out *[]kid) {
	if depth > 6 {
		return
	}
	tasks, err := os.ReadDir(fmt.Sprintf("/proc/%d/task", pid))
	if err != nil {
		return
	}
	psz := int64(os.Getpagesize())
	for _, t := range tasks {
		s, ok := readSmall(fmt.Sprintf("/proc/%d/task/%s/children", pid, t.Name()))
		if !ok {
			continue
		}
		for _, f := range strings.Fields(s) {
			c, err := strconv.Atoi(f)
			if err != nil {
				continue
			}
			k := kid{Pid: c}
			k.Comm, _ = readSmall(fmt.Sprintf("/proc/%d/comm", c))
			if sm, ok := readSmall(fmt.Sprintf("/proc/%d/statm", c)); ok {
				if ff := strings.Fields(sm); len(ff) > 1 {
					if pages, err := strconv.ParseInt(ff[1], 10, 64); err == nil {
						k.RSSkB = pages * psz / 1024
					}
				}
			}
			*out = append(*out, k)
			descendants(c, depth+1, out)
		}
	}
}

type sampler struct {
	phase  atomic.Value // string
	pid    atomic.Int64
	cgDirs []string // created + attached + sampled
	watch  []string // sampled only
	statfs []string
	globs  []string
	tick   int64
	smapsN int64

	// Peak RSS per descendant command name since the last sample, filled by
	// fastKids. Commands msu-collect runs through "eve exec" leave its
	// cgroups, so the cgroup memory watermark does not see them.
	kidsMu  sync.Mutex
	kidsHWM map[string]int64
	out     *bufio.Writer
	outFile *os.File
}

// fastKids polls the descendants of msu-collect every period and keeps, per
// command name, the largest VmHWM (the kernel's own high-water mark of the
// process' RSS) seen since the last sample.
func (s *sampler) fastKids(stop <-chan struct{}, period time.Duration) {
	t := time.NewTicker(period)
	defer t.Stop()
	for {
		select {
		case <-stop:
			return
		case <-t.C:
		}
		pid := int(s.pid.Load())
		if pid <= 0 {
			continue
		}
		var kids []kid
		descendants(pid, 0, &kids)
		if len(kids) == 0 {
			continue
		}
		s.kidsMu.Lock()
		for _, k := range kids {
			v := k.RSSkB
			if st, ok := readSmall(fmt.Sprintf("/proc/%d/status", k.Pid)); ok {
				for _, ln := range strings.Split(st, "\n") {
					if strings.HasPrefix(ln, "VmHWM:") {
						if f := strings.Fields(ln); len(f) > 1 {
							if n, err := strconv.ParseInt(f[1], 10, 64); err == nil && n > v {
								v = n
							}
						}
						break
					}
				}
			}
			if v > s.kidsHWM[k.Comm] {
				s.kidsHWM[k.Comm] = v
			}
		}
		s.kidsMu.Unlock()
	}
}

func (s *sampler) take() {
	sm := sample{T: time.Now().UnixNano(), Phase: s.phase.Load().(string)}

	if st, ok := readSmall("/proc/stat"); ok {
		for _, ln := range strings.Split(st, "\n") {
			if strings.HasPrefix(ln, "cpu") || strings.HasPrefix(ln, "ctxt") ||
				strings.HasPrefix(ln, "processes") || strings.HasPrefix(ln, "procs_") {
				sm.Stat = append(sm.Stat, ln)
			}
		}
	}
	if ds, ok := readSmall("/proc/diskstats"); ok {
		for _, ln := range strings.Split(ds, "\n") {
			f := strings.Fields(ln)
			if len(f) < 14 {
				continue
			}
			if strings.HasPrefix(f[2], "loop") || strings.HasPrefix(f[2], "ram") || strings.HasPrefix(f[2], "zram") {
				continue
			}
			if f[3] == "0" && f[7] == "0" { // never read nor written
				continue
			}
			sm.Disk = append(sm.Disk, strings.Join(f, " "))
		}
	}
	sm.Mem = kvFile("/proc/meminfo", memKeys)
	sm.VM = kvFile("/proc/vmstat", vmKeys)
	sm.PSI = map[string]string{}
	for _, r := range []string{"cpu", "io", "memory"} {
		if v, ok := readSmall("/proc/pressure/" + r); ok {
			sm.PSI[r] = v
		}
	}
	sm.Load, _ = readSmall("/proc/loadavg")

	if pid := int(s.pid.Load()); pid > 0 {
		sm.Pid = pid
		p := fmt.Sprintf("/proc/%d/", pid)
		sm.PStat, _ = readSmall(p + "stat")
		sm.PStatus = statusFile(p + "status")
		sm.PIO = kvFile(p+"io", nil)
		if s.tick%s.smapsN == 0 {
			sm.PSmaps = kvFile(p+"smaps_rollup", nil)
		}
		descendants(pid, 0, &sm.Kids)
	}
	s.kidsMu.Lock()
	if len(s.kidsHWM) > 0 {
		sm.KidsHWM = s.kidsHWM
		s.kidsHWM = map[string]int64{}
	}
	s.kidsMu.Unlock()

	if len(s.cgDirs)+len(s.watch) > 0 {
		sm.CG = map[string]map[string]string{}
		for _, d := range s.cgDirs {
			m := map[string]string{}
			for _, f := range cgFiles {
				if v, ok := readSmall(filepath.Join(d, f)); ok {
					m[f] = v
				}
			}
			sm.CG[d] = m
		}
		// Watch-only (ancestor) cgroups: plain counters only. Deliberately NOT
		// memory.stat / cpu.stat: reading those flushes the kernel's per-cgroup
		// stats for the whole subtree, which would make the identical reads done
		// by msu-collect cheaper than they are without us.
		for _, d := range s.watch {
			m := map[string]string{}
			for _, f := range watchFiles {
				if v, ok := readSmall(filepath.Join(d, f)); ok {
					m[f] = v
				}
			}
			sm.CG[d] = m
		}
		// Reset the v1 memory watermark of our own cgroups after reading it, so
		// that every sample carries the peak usage of the last sampling period
		// (catches short-lived children that a 1 Hz RSS poll would miss).
		for _, d := range s.cgDirs {
			f := filepath.Join(d, "memory.max_usage_in_bytes")
			if _, err := os.Stat(f); err == nil {
				os.WriteFile(f, []byte("0"), 0o644)
			}
		}
	}

	sm.Files = map[string]int64{}
	for _, g := range s.globs {
		matches, _ := filepath.Glob(g)
		for _, m := range matches {
			if fi, err := os.Stat(m); err == nil {
				sm.Files[m] = fi.Size()
			}
		}
	}

	if len(s.statfs) > 0 {
		sm.FS = map[string]int64{}
		for _, p := range s.statfs {
			var st syscall.Statfs_t
			if err := syscall.Statfs(p, &st); err == nil {
				sm.FS[p] = int64(st.Blocks-st.Bfree) * int64(st.Bsize)
			}
		}
	}

	b, err := json.Marshal(&sm)
	if err != nil {
		log.Printf("marshal: %v", err)
		return
	}
	s.out.Write(b)
	s.out.WriteByte('\n')
	if s.tick%10 == 0 {
		s.out.Flush()
	}
	s.tick++
}

func main() {
	var (
		t0Unix  = flag.Int64("t0", 0, "absolute schedule start, unix seconds (0 = now+3s)")
		base    = flag.Duration("base", 300*time.Second, "baseline phase before msu-collect is started")
		initDur = flag.Duration("init", 300*time.Second, "phase that covers msu-collect start + init section")
		win     = flag.Duration("win", 300*time.Second, "length of each on/off window")
		cycles  = flag.Int("cycles", 3, "number of on/off pairs; one more 'on' window is appended")
		period  = flag.Duration("sample", time.Second, "sampling period")
		outDir  = flag.String("outdir", "/run/msu-overhead", "directory for samples.jsonl, phases.tsv, meta.json (ideally tmpfs)")
		cgList  = flag.String("cgroups", "", "comma-separated cgroup directories to create, attach msu-collect to and sample")
		globs   = flag.String("files", "", "comma-separated globs of files whose size is recorded")
		watchL  = flag.String("watch", "", "comma-separated cgroup directories that are only sampled (never created/attached)")
		statfsL = flag.String("statfs", "", "comma-separated paths whose filesystem used-bytes are recorded")
		msuLog  = flag.String("msu-log", "", "file receiving msu-collect stdout+stderr (default <outdir>/msu-collect.log)")
		smapsN  = flag.Int64("smaps-every", 10, "read smaps_rollup every N samples")
		noStops = flag.Bool("no-stops", false, "never SIGSTOP msu-collect (off windows are then just labels)")
		kidsPer = flag.Duration("kids-poll", 100*time.Millisecond, "period of the fast poll that tracks the peak RSS of msu-collect's descendants (0 = off)")
	)
	flag.Parse()
	msuArgs := flag.Args()
	if len(msuArgs) == 0 {
		log.Fatal("usage: msuohead [flags] -- msu-collect [args]")
	}
	if err := os.MkdirAll(*outDir, 0o755); err != nil {
		log.Fatal(err)
	}
	if *msuLog == "" {
		*msuLog = filepath.Join(*outDir, "msu-collect.log")
	}
	lf, err := os.OpenFile(filepath.Join(*outDir, "msuohead.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		log.Fatal(err)
	}
	log.SetOutput(lf)
	log.SetFlags(log.LstdFlags | log.Lmicroseconds | log.LUTC)

	var cgDirs []string
	for _, d := range strings.Split(*cgList, ",") {
		if d = strings.TrimSpace(d); d != "" {
			if err := os.MkdirAll(d, 0o755); err != nil {
				log.Printf("cgroup mkdir %s: %v (skipped)", d, err)
				continue
			}
			cgDirs = append(cgDirs, d)
		}
	}
	var fileGlobs []string
	for _, g := range strings.Split(*globs, ",") {
		if g = strings.TrimSpace(g); g != "" {
			fileGlobs = append(fileGlobs, g)
		}
	}

	split := func(v string) (r []string) {
		for _, x := range strings.Split(v, ",") {
			if x = strings.TrimSpace(x); x != "" {
				r = append(r, x)
			}
		}
		return r
	}
	watch, statfs := split(*watchL), split(*statfsL)

	t0 := time.Now().Add(3 * time.Second)
	if *t0Unix > 0 {
		t0 = time.Unix(*t0Unix, 0)
	}

	type event struct {
		at     time.Duration
		phase  string
		action string // "", start, stop, cont, end
	}
	var evs []event
	off := time.Duration(0)
	evs = append(evs, event{off, "base", ""})
	off += *base
	evs = append(evs, event{off, "init", "start"})
	off += *initDur
	for i := 1; i <= *cycles; i++ {
		evs = append(evs, event{off, fmt.Sprintf("on%d", i), "cont"})
		off += *win
		evs = append(evs, event{off, fmt.Sprintf("off%d", i), "stop"})
		off += *win
	}
	evs = append(evs, event{off, fmt.Sprintf("on%d", *cycles+1), "cont"})
	off += *win
	evs = append(evs, event{off, "done", "end"})

	hn, _ := os.Hostname()
	clk := 100
	if o, err := exec.Command("getconf", "CLK_TCK").Output(); err == nil {
		if v, err := strconv.Atoi(strings.TrimSpace(string(o))); err == nil {
			clk = v
		}
	}
	selfCG, _ := readSmall("/proc/self/cgroup")
	meta := map[string]any{
		"hostname": hn, "t0_unix": t0.Unix(), "clk_tck": clk, "pagesize": os.Getpagesize(),
		"cgroups": cgDirs, "watch": watch, "statfs": statfs, "msu_args": msuArgs, "sample_period_ns": period.Nanoseconds(),
		"self_cgroup": selfCG, "kids_poll_ns": kidsPer.Nanoseconds(), "schedule": func() []map[string]any {
			var r []map[string]any
			for _, e := range evs {
				r = append(r, map[string]any{"at_s": e.at.Seconds(), "phase": e.phase, "action": e.action})
			}
			return r
		}(),
	}
	if b, err := json.MarshalIndent(meta, "", " "); err == nil {
		os.WriteFile(filepath.Join(*outDir, "meta.json"), b, 0o644)
	}

	sf, err := os.Create(filepath.Join(*outDir, "samples.jsonl"))
	if err != nil {
		log.Fatal(err)
	}
	s := &sampler{kidsHWM: map[string]int64{}, cgDirs: cgDirs, watch: watch, statfs: statfs, globs: fileGlobs, smapsN: *smapsN, outFile: sf, out: bufio.NewWriterSize(sf, 1<<20)}
	s.phase.Store("pre")

	pf, err := os.Create(filepath.Join(*outDir, "phases.tsv"))
	if err != nil {
		log.Fatal(err)
	}
	mark := func(name string) {
		fmt.Fprintf(pf, "%d\t%s\n", time.Now().UnixNano(), name)
		pf.Sync()
		s.phase.Store(name)
		log.Printf("phase %s", name)
	}

	var msuPid int
	sig := func(sg syscall.Signal) {
		if msuPid > 0 {
			if err := syscall.Kill(msuPid, sg); err != nil {
				log.Printf("kill(%d, %v): %v", msuPid, sg, err)
			}
		}
	}
	// msu-collect must never be left stopped, whatever happens to us.
	sigCh := make(chan os.Signal, 2)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM, syscall.SIGHUP)
	go func() {
		sg := <-sigCh
		log.Printf("got %v: resuming msu-collect and exiting", sg)
		sig(syscall.SIGCONT)
		s.out.Flush()
		os.Exit(1)
	}()

	stopSampler := make(chan struct{})
	samplerDone := make(chan struct{})
	if *kidsPer > 0 {
		go s.fastKids(stopSampler, *kidsPer)
	}
	go func() {
		defer close(samplerDone)
		next := time.Now().Truncate(*period).Add(*period)
		for {
			select {
			case <-stopSampler:
				return
			case <-time.After(time.Until(next)):
			}
			s.take()
			next = next.Add(*period)
			if d := time.Until(next); d < 0 { // fell behind: resync
				next = time.Now().Truncate(*period).Add(*period)
			}
		}
	}()

	for _, e := range evs {
		time.Sleep(time.Until(t0.Add(e.at)))
		switch e.action {
		case "start":
			script := `for d in $MSU_CG_DIRS; do echo $$ > "$d/cgroup.procs" || echo "cgroup attach failed: $d" >&2; done; unset MSU_CG_DIRS; exec "$@"`
			cmd := exec.Command("/bin/sh", append([]string{"-c", script, "sh"}, msuArgs...)...)
			cmd.Env = append(os.Environ(), "MSU_CG_DIRS="+strings.Join(cgDirs, " "))
			ml, err := os.OpenFile(*msuLog, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
			if err != nil {
				log.Fatalf("msu log: %v", err)
			}
			cmd.Stdout, cmd.Stderr = ml, ml
			cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
			if err := cmd.Start(); err != nil {
				log.Fatalf("starting msu-collect: %v", err)
			}
			msuPid = cmd.Process.Pid
			s.pid.Store(int64(msuPid))
			os.WriteFile(filepath.Join(*outDir, "msu-collect.pid"), []byte(strconv.Itoa(msuPid)+"\n"), 0o644)
			log.Printf("started msu-collect pid %d: %v", msuPid, msuArgs)
			go func() {
				err := cmd.Wait()
				log.Printf("msu-collect (pid %d) EXITED: %v", msuPid, err)
			}()
		case "stop":
			if !*noStops {
				sig(syscall.SIGSTOP)
			}
		case "cont":
			if !*noStops {
				sig(syscall.SIGCONT)
			}
		case "end":
			sig(syscall.SIGCONT)
		}
		mark(e.phase)
	}

	close(stopSampler)
	<-samplerDone
	s.out.Flush()
	sf.Close()
	pf.Close()
	os.WriteFile(filepath.Join(*outDir, "DONE"), []byte(time.Now().UTC().Format(time.RFC3339)+"\n"), 0o644)
	log.Printf("schedule finished; msu-collect pid %d left running", msuPid)
}
