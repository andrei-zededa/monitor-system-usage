package msucollect

import (
	"fmt"
	"log"
	"os"
	"strings"
	"time"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

// Collector manages the data collection loop.
type Collector struct {
	writer        *msuformat.Writer
	interval      time.Duration
	flushInterval int // flush every N collection intervals (0 = every interval)
	namespaces    []string
	cgroupV       int
	hz            int
	psz           int
	version       string

	// Invocation metadata, captured at startup and emitted in the header.
	cmdLine []string
	env     map[string]string
	envMode string

	// Dynamic state refreshed each A section.
	interfaces   []string
	procs        []procEntry // every process with its comm
	qemus        []qemuProc
	zfsPools     []string // imported ZFS pools
	zfsBFiles    []string // their kstat files read every B section
	zfsAFiles    []string // and the ones read every A section
	smartDisks   []string // disks queried with smartctl
	cgroupPaths  []string
	nsInterfaces map[string][]string // ns -> interfaces

	// Continuous ICMP echo monitors, sampled in every B section.
	pings []*PingMonitor

	// What the smartctl queries of earlier A sections left behind, see
	// smartQueries.
	smart *smartQueries

	// k3s enables the K3s / Longhorn sources in every A section, see
	// EnableK3s.
	k3s bool

	// Output rotation, see SetRotation. maxSize == 0 disables it.
	maxSize  int64
	maxFiles int
	segment  int // current segment number, carried in the header

	// Init-section outputs, retained so they can be replayed at the start
	// of every rotated segment without re-running the commands.
	initCache []cachedSample
}

// cachedSample is one collected output kept in memory for replay.
type cachedSample struct {
	section, cmd, ns string
	ts               int64
	out, err         string
}

// NewCollector creates a Collector.
func NewCollector(w *msuformat.Writer, interval time.Duration, flushInterval int,
	namespaces, cmdLine []string, env map[string]string, envMode, version string,
) *Collector {
	cgv := detectCgroupVersion()
	if flushInterval < 1 {
		flushInterval = 1
	}
	return &Collector{
		writer:        w,
		interval:      interval,
		flushInterval: flushInterval,
		namespaces:    namespaces,
		cgroupV:       cgv,
		hz:            getConf("CLK_TCK"),
		psz:           getConf("PAGESIZE"),
		version:       version,
		cmdLine:       cmdLine,
		env:           env,
		envMode:       envMode,
		nsInterfaces:  make(map[string][]string),
		smart:         newSmartQueries(),
	}
}

// AddPingMonitor registers an ICMP echo monitor. It is started when Run
// begins and its counters are written as a B-section sample (cmd
// "ping <ip>") every interval. Must be called before Run.
func (c *Collector) AddPingMonitor(m *PingMonitor) {
	c.pings = append(c.pings, m)
}

// SetRotation enables logrotate-style rotation of the output file. Once
// the current file has reached maxSize bytes (checked at every A-section
// boundary, and once at startup) the writer rotates it and the collector
// starts a new self-contained segment: a fresh header with an incremented
// segment number followed by a replay of the cached init-section outputs.
// At most maxFiles files are kept, including the current one. Requires a
// file-backed writer. Must be called before Run.
func (c *Collector) SetRotation(maxSize int64, maxFiles int) {
	c.maxSize = maxSize
	c.maxFiles = maxFiles
}

// readKernelFile reads a /proc/sys/kernel/* file, trims whitespace, and returns
// the content. Returns "" on any error (kernel file missing, permission denied, etc.).
func readKernelFile(name string) string {
	data, err := os.ReadFile("/proc/sys/kernel/" + name)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(data))
}

// WriteHeader writes the initial header record.
func (c *Collector) WriteHeader() error {
	return c.writer.WriteHeader(&msuformat.Header{
		TS:            msuformat.NowNanos(),
		MsuVer:        c.version,
		HZ:            c.hz,
		PSZ:           c.psz,
		CgroupV:       c.cgroupV,
		Hostname:      readKernelFile("hostname"),
		KernelOSType:  readKernelFile("ostype"),
		KernelRelease: readKernelFile("osrelease"),
		KernelVersion: readKernelFile("version"),
		IntervalNS:    c.interval.Nanoseconds(),
		FlushEveryN:   c.flushInterval,
		CmdLine:       c.cmdLine,
		Env:           c.env,
		EnvMode:       c.envMode,
		Segment:       c.segment,
	})
}

// runSource executes a single source and returns its output together
// with an error message (empty on success). Partial output is returned
// even when the command failed.
func (c *Collector) runSource(src Source) (out, errMsg string) {
	var err error
	switch src.Type {
	case "file":
		if src.NS != "" {
			out, err = readFileInNS(src.NS, src.Path)
		} else {
			out, err = readFile(src.Path)
		}
	case "exec":
		switch {
		case src.NS != "":
			out, err = runCmdInNS(src.NS, src.Args)
		case src.Timeout > 0:
			out, err = runCmdTimeout(src.Args, src.Timeout)
		default:
			out, err = runCmd(src.Args)
		}
	}
	if err != nil {
		errMsg = err.Error()
	}
	return out, errMsg
}

// collectSource collects a single source and writes the sample.
func (c *Collector) collectSource(src Source, seq int64) {
	out, errMsg := c.runSource(src)
	if err := c.writer.WriteSample(src.Section, src.Cmd, src.NS, seq,
		msuformat.NowNanos(), out, errMsg); err != nil {
		log.Printf("warning: failed to write sample for %q: %v", src.Cmd, err)
	}
}

// writeCached writes a retained sample with seq 0 and its original
// timestamp.
func (c *Collector) writeCached(s cachedSample) {
	if err := c.writer.WriteSample(s.section, s.cmd, s.ns, 0, s.ts,
		s.out, s.err); err != nil {
		log.Printf("warning: failed to write sample for %q: %v", s.cmd, err)
	}
}

// collectInit runs the one-time init sources, writes their samples (seq
// 0) and retains the results in initCache so maybeRotate can replay them
// into every new segment. The replay matters: the init section includes
// two 60-second fio benchmarks that must not be re-run on each rotation.
func (c *Collector) collectInit() {
	for _, src := range initSources() {
		out, errMsg := c.runSource(src)
		s := cachedSample{
			section: src.Section, cmd: src.Cmd, ns: src.NS,
			ts: msuformat.NowNanos(), out: out, err: errMsg,
		}
		c.initCache = append(c.initCache, s)
		c.writeCached(s)
	}
}

// maybeRotate rotates the output file once it has reached maxSize and
// starts a new self-contained segment: a fresh header (with the segment
// number incremented) followed by a replay of the init-section outputs,
// flushed immediately so the new file never sits headerless on disk. If
// the rotation fails it logs and keeps writing to the current file; the
// next call tries again.
func (c *Collector) maybeRotate() {
	if c.maxSize <= 0 || c.writer.Size() < c.maxSize {
		return
	}
	if err := c.writer.Rotate(c.maxFiles); err != nil {
		log.Printf("warning: output rotation failed: %v", err)
		return
	}
	c.segment++
	log.Printf("rotated %s (segment %d, keeping at most %d files)",
		c.writer.Path(), c.segment, c.maxFiles)

	if err := c.WriteHeader(); err != nil {
		log.Printf("warning: failed to write segment header: %v", err)
	}
	for _, s := range c.initCache {
		c.writeCached(s)
	}
	if err := c.writer.Flush(); err != nil {
		log.Printf("warning: flush failed: %v", err)
	}
}

// collectAll collects a list of sources sequentially.
func (c *Collector) collectAll(sources []Source, seq int64) {
	for _, src := range sources {
		c.collectSource(src, seq)
	}
}

// refreshDynamicState re-discovers interfaces, processes (QEMU among them),
// cgroup paths, ZFS pools and disks.
func (c *Collector) refreshDynamicState() {
	c.interfaces = discoverInterfaces()
	c.procs = scanProcComms("/proc")
	c.qemus = discoverQEMUFrom("/proc", c.procs)
	c.refreshZFS()
	c.smartDisks = discoverSMARTDisks(sysBlockDir)
	c.cgroupPaths = discoverCgroupPaths(c.cgroupV)

	for _, ns := range c.namespaces {
		c.nsInterfaces[ns] = discoverInterfacesIn(ns)
	}
}

// collectASection collects all A-section data.
func (c *Collector) collectASection(seq int64) {
	c.refreshDynamicState()

	// Refresh HZ/PSZ (the shell script does this each A section).
	c.hz = getConf("CLK_TCK")
	c.psz = getConf("PAGESIZE")

	// Static A sources.
	c.collectAll(staticASources(), seq)

	// Per-process I/O counters.
	c.collectProcIO(seq)

	// Per-interface sources (root namespace).
	for _, intf := range c.interfaces {
		c.collectAll(interfaceSources(intf, ""), seq)
	}

	// Per-namespace sources.
	for _, ns := range c.namespaces {
		c.collectAll(nsSources(ns), seq)
		for _, intf := range c.nsInterfaces[ns] {
			c.collectAll(interfaceSources(intf, ns), seq)
		}
	}

	// ZFS: transaction group history and the zpool commands.
	c.collectZFSASection(seq)

	// SMART data of every disk.
	c.collectSMART(seq)

	// K3s / Longhorn sources.
	if c.k3s {
		c.collectK3s(seq)
	}
}

// collectBSection collects all B-section data.
func (c *Collector) collectBSection(seq int64) {
	// Static B sources.
	c.collectAll(staticBSources(), seq)

	// Dynamic cgroup sources.
	c.collectAll(cgroupSources(c.cgroupPaths), seq)

	// ZFS kernel statistics.
	c.collectAll(zfsBSources(c.zfsBFiles), seq)

	// Per-QEMU process sources.
	for _, q := range c.qemus {
		c.collectAll(qemuSources(q), seq)
	}

	// Ping monitor counters.
	for _, m := range c.pings {
		out, errMsg := m.Sample()
		if err := c.writer.WriteSample("B", m.Cmd(), "", seq,
			msuformat.NowNanos(), out, errMsg); err != nil {
			log.Printf("warning: failed to write sample for %q: %v", m.Cmd(), err)
		}
	}
}

// Run executes the collection loop until stop is closed.
func (c *Collector) Run(stop <-chan struct{}) error {
	// Ping monitors run for the whole session, including the init phase,
	// so the first B sample already reflects any early loss.
	for _, m := range c.pings {
		m.Start()
	}
	defer func() {
		for _, m := range c.pings {
			m.Stop()
		}
	}()

	// Install tools (best effort, like the shell script).
	installTools()

	// A pre-existing file that is already over the limit (a restart on
	// top of a long capture) is rotated right away so the header below
	// lands in a fresh file. No replay is needed here: the header and the
	// init collection follow immediately.
	if c.maxSize > 0 && c.writer.Size() >= c.maxSize {
		if err := c.writer.Rotate(c.maxFiles); err != nil {
			log.Printf("warning: output rotation failed: %v", err)
		} else {
			log.Printf("rotated %s at startup (keeping at most %d files)",
				c.writer.Path(), c.maxFiles)
		}
	}

	if err := c.WriteHeader(); err != nil {
		return fmt.Errorf("writing header: %w", err)
	}

	// One-time init collection.
	c.collectInit()
	if err := c.writer.Flush(); err != nil {
		return fmt.Errorf("flushing init data: %w", err)
	}

	var seq int64
	for {
		if seq%3 == 0 {
			c.maybeRotate()
			c.collectASection(seq)
		}

		c.collectBSection(seq)

		if (seq+1)%int64(c.flushInterval) == 0 {
			if err := c.writer.Flush(); err != nil {
				log.Printf("warning: flush failed: %v", err)
			}
		}

		seq++

		select {
		case <-stop:
			return nil
		case <-time.After(c.interval):
		}
	}
}

// installTools runs apk add for required tools (best effort).
func installTools() {
	out, err := runCmd([]string{"apk", "add", "--no-cache", "musl-utils", "iproute2", "ethtool", "fio", "smartmontools"})
	if err != nil {
		fmt.Fprintf(os.Stderr, "apk add warning: %v\n", err)
	} else {
		fmt.Fprintf(os.Stderr, "%s\n", out)
	}
}
