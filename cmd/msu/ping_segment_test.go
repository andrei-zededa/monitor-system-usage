package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

// A header with Segment > 0 comes from output rotation: the collector (and
// its ping monitors, whose counters are cumulative) kept running, so it must
// neither start a new run nor reset the interval baseline. A mid-stream
// header with Segment 0 is a genuine new run and must.
func TestCollectPingSamplesSegmentHeadersAreNotRuns(t *testing.T) {
	t0 := time.Date(2026, 11, 4, 10, 0, 0, 0, time.UTC)
	type ping struct {
		seq int64
		ts  time.Time
		tx  uint64
	}
	// segment encodes one self-contained file (header + samples) the way
	// the collector writes it: a fresh writer, so every source gets its
	// own SourceDef after the header.
	segment := func(seg int, ts time.Time, pings ...ping) []byte {
		t.Helper()
		var buf bytes.Buffer
		w := msuformat.NewWriter(&buf)
		if err := w.WriteHeader(&msuformat.Header{
			TS: ts.UnixNano(), IntervalNS: int64(time.Second),
			EnvMode: msuformat.EnvModeNone, Segment: seg,
		}); err != nil {
			t.Fatal(err)
		}
		for _, p := range pings {
			out := strings.Join(pingLines(pingCounters{Target: "10.0.0.1", Mode: "raw", TX: p.tx, RX: p.tx}), "\n")
			if err := w.WriteSample("B", "ping 10.0.0.1", "", p.seq, p.ts.UnixNano(), out, ""); err != nil {
				t.Fatal(err)
			}
		}
		if err := w.Flush(); err != nil {
			t.Fatal(err)
		}
		return buf.Bytes()
	}

	var file []byte
	file = append(file, segment(0, t0,
		ping{0, t0.Add(1 * time.Second), 10},
		ping{1, t0.Add(2 * time.Second), 20})...)
	// Rotation: same run continues, counters keep counting.
	file = append(file, segment(1, t0.Add(2500*time.Millisecond),
		ping{2, t0.Add(3 * time.Second), 30})...)
	// Genuine new run: counters restart.
	file = append(file, segment(0, t0.Add(10*time.Second),
		ping{0, t0.Add(11 * time.Second), 5})...)

	path := filepath.Join(t.TempDir(), "msu.cbor")
	if err := os.WriteFile(path, file, 0o644); err != nil {
		t.Fatal(err)
	}

	pf, err := collectPingSamples(path)
	if err != nil {
		t.Fatal(err)
	}
	if len(pf.Runs) != 2 {
		t.Fatalf("got %d runs, want 2 (segment header must not count)", len(pf.Runs))
	}
	if !pf.Runs[1].Start.Equal(t0.Add(10 * time.Second)) {
		t.Errorf("run 2 start = %s, want %s", pf.Runs[1].Start, t0.Add(10*time.Second))
	}
	samples := pf.Samples["10.0.0.1"]
	if len(samples) != 4 {
		t.Fatalf("got %d samples, want 4", len(samples))
	}
	for i, want := range []int{0, 0, 0, 1} {
		if samples[i].Run != want {
			t.Errorf("sample %d run = %d, want %d", i, samples[i].Run, want)
		}
	}

	ivals := pingIntervals(samples, pf.Runs)
	if len(ivals) != 4 {
		t.Fatalf("got %d intervals, want 4", len(ivals))
	}
	// Across the rotation: a normal delta against the previous sample.
	if iv := ivals[2]; iv.NewRun || iv.TX != 10 || !iv.Start.Equal(samples[1].Time) {
		t.Errorf("interval after segment header = %+v, want NewRun=false TX=10 Start=%s",
			iv, samples[1].Time)
	}
	// Across the real new run: diffed against zero from the run start.
	if iv := ivals[3]; !iv.NewRun || iv.TX != 5 || !iv.Start.Equal(pf.Runs[1].Start) {
		t.Errorf("interval after new-run header = %+v, want NewRun=true TX=5 Start=%s",
			iv, pf.Runs[1].Start)
	}
}
