package msucollect

import (
	"fmt"
	"log"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

// procIOCmd is the cmd of the per-process I/O table. Like "ping <ip>" it is
// a synthetic source: the table is assembled by the collector from the io
// file of every process, no command is run.
const procIOCmd = "cat /proc/*/io"

// procIOFields are the counters of /proc/<pid>/io, in the order of the
// table columns.
var procIOFields = []string{
	"rchar", "wchar", "syscr", "syscw", "read_bytes", "write_bytes", "cancelled_write_bytes",
}

// procIOHeader is the first line of the table.
var procIOHeader = "pid " + strings.Join(procIOFields, " ") + " comm"

// procIOTable builds the per-process I/O table: the raw material of an
// iotop-style "who is doing the I/O" view. One line per process, sorted by
// PID:
//
//	pid rchar wchar syscr syscw read_bytes write_bytes cancelled_write_bytes comm
//
// The counters are cumulative since the process started, so the I/O done in
// an interval is the difference between two samples. read_bytes and
// write_bytes are what the process caused to be fetched from, or sent to,
// the storage layer; rchar and wchar are what it passed through read and
// write system calls, which includes pipes, sockets and /proc. comm comes
// last because it can contain spaces.
//
// Only processes with a non-zero read_bytes or write_bytes are listed, the
// ones that have touched storage at all. On a system with hundreds of
// processes that leaves out most of them, which never do.
//
// Kernel threads are processes too and are listed when they qualify.
// Processes that exit between the scan and the read, or whose io file
// cannot be read, are skipped.
func procIOTable(procRoot string, procs []procEntry) string {
	var b strings.Builder
	b.WriteString(procIOHeader)
	values := make([]string, len(procIOFields))
	for _, p := range procs {
		data, err := os.ReadFile(filepath.Join(procRoot, strconv.Itoa(p.pid), "io"))
		if err != nil {
			continue
		}
		if !parseProcIO(string(data), values) {
			continue
		}
		if values[4] == "0" && values[5] == "0" { // read_bytes, write_bytes
			continue
		}
		fmt.Fprintf(&b, "\n%d %s %s", p.pid, strings.Join(values, " "), p.comm)
	}
	return b.String()
}

// parseProcIO fills values, in procIOFields order, from the content of a
// /proc/<pid>/io file. It reports whether every field was found.
func parseProcIO(content string, values []string) bool {
	for i := range values {
		values[i] = ""
	}
	for _, line := range strings.Split(content, "\n") {
		key, val, ok := strings.Cut(line, ":")
		if !ok {
			continue
		}
		for i, name := range procIOFields {
			if key == name {
				values[i] = strings.TrimSpace(val)
			}
		}
	}
	for _, v := range values {
		if v == "" {
			return false
		}
	}
	return true
}

// collectProcIO writes the per-process I/O table as an A-section sample,
// built from the process list of the last discovery.
func (c *Collector) collectProcIO(seq int64) {
	out := procIOTable("/proc", c.procs)
	if err := c.writer.WriteSample("A", procIOCmd, "", seq,
		msuformat.NowNanos(), out, ""); err != nil {
		log.Printf("warning: failed to write sample for %q: %v", procIOCmd, err)
	}
}
