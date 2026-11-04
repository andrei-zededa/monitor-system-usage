package msucollect

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

func newTestCollector(t *testing.T) (*Collector, *msuformat.Writer, string) {
	t.Helper()
	p := filepath.Join(t.TempDir(), "msu.cbor")
	w, err := msuformat.NewFileWriter(p)
	if err != nil {
		t.Fatal(err)
	}
	c := NewCollector(w, time.Second, 1, nil, []string{"test"}, nil, msuformat.EnvModeNone, "test")
	return c, w, p
}

func readSegment(t *testing.T, path string) (*msuformat.Header, []*msuformat.Sample) {
	t.Helper()
	f, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	r := msuformat.NewReader(f)
	h, err := r.ReadHeader()
	if err != nil {
		t.Fatalf("%s: ReadHeader: %v", path, err)
	}
	r.OnHeader = func(h *msuformat.Header) {
		t.Errorf("%s: unexpected mid-stream header (segment %d)", path, h.Segment)
	}
	var samples []*msuformat.Sample
	for {
		s, err := r.Next()
		if err != nil {
			t.Fatalf("%s: Next: %v", path, err)
		}
		if s == nil {
			return h, samples
		}
		samples = append(samples, s)
	}
}

func TestMaybeRotateReplaysInitAndHeader(t *testing.T) {
	c, w, p := newTestCollector(t)
	c.SetRotation(1, 2) // any non-empty file is over the limit
	c.initCache = []cachedSample{
		{section: "init", cmd: "lscpu", ts: 100, out: "CPU(s): 4\n"},
		{section: "init", cmd: "dmidecode", ts: 200, err: "boom"},
	}

	if err := c.WriteHeader(); err != nil {
		t.Fatal(err)
	}
	c.maybeRotate()
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}

	if c.segment != 1 {
		t.Errorf("segment = %d, want 1", c.segment)
	}

	h, samples := readSegment(t, p+".1")
	if h.Segment != 0 {
		t.Errorf("rotated-out header Segment = %d, want 0", h.Segment)
	}
	if len(samples) != 0 {
		t.Errorf("rotated-out file has %d samples, want 0", len(samples))
	}

	h, samples = readSegment(t, p)
	if h.Segment != 1 {
		t.Errorf("new header Segment = %d, want 1", h.Segment)
	}
	if len(samples) != 2 {
		t.Fatalf("new file has %d samples, want 2 replayed init samples", len(samples))
	}
	for i, want := range c.initCache {
		got := samples[i]
		if got.Section != "init" || got.Cmd != want.cmd || got.TS != want.ts ||
			got.Seq != 0 || got.Out != want.out || got.Err != want.err {
			t.Errorf("replayed sample %d = %+v, want %+v (section init, seq 0)", i, got, want)
		}
	}
}

func TestMaybeRotateBelowThreshold(t *testing.T) {
	c, w, p := newTestCollector(t)
	c.SetRotation(1<<30, 2)

	if err := c.WriteHeader(); err != nil {
		t.Fatal(err)
	}
	c.maybeRotate()
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}

	if c.segment != 0 {
		t.Errorf("segment = %d, want 0", c.segment)
	}
	if _, err := os.Stat(p + ".1"); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("%s.1 should not exist (stat err: %v)", p, err)
	}
}

func TestMaybeRotateDisabledByDefault(t *testing.T) {
	c, w, p := newTestCollector(t)

	if err := c.WriteHeader(); err != nil {
		t.Fatal(err)
	}
	c.maybeRotate()
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}

	if c.segment != 0 {
		t.Errorf("segment = %d, want 0", c.segment)
	}
	if _, err := os.Stat(p + ".1"); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("%s.1 should not exist (stat err: %v)", p, err)
	}
}

func TestRunRejectsBadRotationConfig(t *testing.T) {
	// Already cancelled so that, should validation ever let a config
	// through, Run stops at the first loop iteration.
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	var buf bytes.Buffer
	if err := Run(ctx, Config{Writer: msuformat.NewWriter(&buf), MaxSize: 1}); err == nil {
		t.Error("Run with MaxSize on a non-file Writer succeeded, want error")
	}

	w, err := msuformat.NewFileWriter(filepath.Join(t.TempDir(), "msu.cbor"))
	if err != nil {
		t.Fatal(err)
	}
	defer w.Close()
	if err := Run(ctx, Config{Writer: w, MaxSize: 1, MaxFiles: -1}); err == nil {
		t.Error("Run with MaxFiles -1 succeeded, want error")
	}
	if err := Run(ctx, Config{Writer: w, MaxSize: -1}); err == nil {
		t.Error("Run with negative MaxSize succeeded, want error")
	}
	if w.Size() != 0 {
		t.Errorf("validation failures wrote %d bytes, want 0", w.Size())
	}
}
