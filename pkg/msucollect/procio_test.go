package msucollect

import (
	"strings"
	"testing"
)

const ioFileTmpl = "rchar: RCHAR\nwchar: 2000\nsyscr: 30\nsyscw: 40\nread_bytes: RB\nwrite_bytes: WB\ncancelled_write_bytes: 7\n"

func ioFile(rchar, readBytes, writeBytes string) string {
	return strings.NewReplacer("RCHAR", rchar, "RB", readBytes, "WB", writeBytes).Replace(ioFileTmpl)
}

func TestParseProcIO(t *testing.T) {
	values := make([]string, len(procIOFields))
	if !parseProcIO(ioFile("1000", "4096", "8192"), values) {
		t.Fatal("complete io file rejected")
	}
	want := []string{"1000", "2000", "30", "40", "4096", "8192", "7"}
	for i := range want {
		if values[i] != want[i] {
			t.Errorf("%s = %q, want %q", procIOFields[i], values[i], want[i])
		}
	}
	// A kernel without task I/O accounting only has the character counters.
	if parseProcIO("rchar: 1\nwchar: 2\nsyscr: 3\nsyscw: 4\n", values) {
		t.Error("io file without the byte counters accepted")
	}
	if parseProcIO("", values) {
		t.Error("empty io file accepted")
	}
}

func TestProcIOTable(t *testing.T) {
	f := newFakeProc(t)
	f.write("10/io", ioFile("1000", "4096", "0")) // has read from storage
	f.write("11/io", ioFile("999999", "0", "0"))  // pipes and /proc only: left out
	f.write("13/io", ioFile("5", "0", "12288"))   // has written
	f.write("14/io", "rchar: 1\nwchar: 2\n")      // incomplete: skipped
	procs := []procEntry{
		{10, "etcd"}, {11, "sleep"}, {12, "gone"}, // 12 exited: no io file
		{13, "tmux: server"}, {14, "odd"},
	}

	got := procIOTable(f.root, procs)
	want := strings.Join([]string{
		"pid rchar wchar syscr syscw read_bytes write_bytes cancelled_write_bytes comm",
		"10 1000 2000 30 40 4096 0 7 etcd",
		"13 5 2000 30 40 0 12288 7 tmux: server",
	}, "\n")
	if got != want {
		t.Errorf("table =\n%s\nwant\n%s", got, want)
	}

	// No process qualifies: the header alone, so the columns stay documented.
	if got := procIOTable(f.root, []procEntry{{11, "sleep"}}); got != procIOHeader {
		t.Errorf("empty table = %q, want the header %q", got, procIOHeader)
	}
}

func TestCollectProcIOWritesOneASample(t *testing.T) {
	c, w, p := newTestCollector(t)
	if err := c.WriteHeader(); err != nil {
		t.Fatal(err)
	}
	c.procs = scanProcComms("/proc")
	if len(c.procs) == 0 {
		t.Skip("no /proc here")
	}
	c.collectProcIO(3)
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	_, samples := readSegment(t, p)
	if len(samples) != 1 {
		t.Fatalf("%d samples, want 1: one table for all processes, not one source per PID", len(samples))
	}
	s := samples[0]
	if s.Cmd != procIOCmd || s.Section != "A" || s.Seq != 3 || s.Err != "" {
		t.Errorf("sample = %q %s seq %d err %q, want %q A seq 3 no error", s.Cmd, s.Section, s.Seq, s.Err, procIOCmd)
	}
	if !strings.HasPrefix(s.Out, procIOHeader) {
		t.Errorf("table does not start with the header: %.80q", s.Out)
	}
	// Whatever is listed must be parseable: pid, seven counters, comm.
	for _, line := range strings.Split(s.Out, "\n")[1:] {
		if f := strings.SplitN(line, " ", 9); len(f) != 9 || f[8] == "" {
			t.Errorf("malformed row %q", line)
		}
	}
}
