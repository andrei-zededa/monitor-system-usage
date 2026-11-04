package msuformat

import (
	"bytes"
	"errors"
	"io"
	"os"
	"path/filepath"
	"testing"

	"github.com/fxamacker/cbor/v2"
)

func writeTestFile(t *testing.T, path, content string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func assertFileContent(t *testing.T, path, want string) {
	t.Helper()
	got, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("%s: %v", path, err)
	}
	if string(got) != want {
		t.Errorf("%s = %q, want %q", path, got, want)
	}
}

func assertMissing(t *testing.T, path string) {
	t.Helper()
	if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("%s should not exist (stat err: %v)", path, err)
	}
}

func TestRotateFilesShiftsAndDropsOldest(t *testing.T) {
	p := filepath.Join(t.TempDir(), "msu.cbor")
	writeTestFile(t, p, "cur")
	writeTestFile(t, p+".1", "one")
	writeTestFile(t, p+".2", "two")

	if err := rotateFiles(p, 3); err != nil {
		t.Fatal(err)
	}
	assertMissing(t, p)
	assertFileContent(t, p+".1", "cur")
	assertFileContent(t, p+".2", "one")
	assertMissing(t, p+".3")
}

func TestRotateFilesMissingIntermediates(t *testing.T) {
	p := filepath.Join(t.TempDir(), "msu.cbor")
	writeTestFile(t, p, "cur")

	if err := rotateFiles(p, 3); err != nil {
		t.Fatal(err)
	}
	assertMissing(t, p)
	assertFileContent(t, p+".1", "cur")
	assertMissing(t, p+".2")
}

func TestRotateFilesMaxFilesOne(t *testing.T) {
	p := filepath.Join(t.TempDir(), "msu.cbor")
	writeTestFile(t, p, "cur")
	writeTestFile(t, p+".1", "one")

	if err := rotateFiles(p, 1); err != nil {
		t.Fatal(err)
	}
	assertMissing(t, p)
	assertFileContent(t, p+".1", "one")
}

func TestRotateFilesRejectsZero(t *testing.T) {
	p := filepath.Join(t.TempDir(), "msu.cbor")
	writeTestFile(t, p, "cur")
	for _, n := range []int{0, -1} {
		if err := rotateFiles(p, n); err == nil {
			t.Errorf("rotateFiles(%d) succeeded, want error", n)
		}
	}
	assertFileContent(t, p, "cur")
}

// readStream reads a whole CBOR stream and returns its first header, every
// sample, and every mid-stream header (in order).
func readStream(t *testing.T, r io.Reader) (*Header, []*Sample, []*Header) {
	t.Helper()
	rd := NewReader(r)
	h, err := rd.ReadHeader()
	if err != nil {
		t.Fatalf("ReadHeader: %v", err)
	}
	var mid []*Header
	rd.OnHeader = func(h *Header) { mid = append(mid, h) }
	var samples []*Sample
	for {
		s, err := rd.Next()
		if err != nil {
			t.Fatalf("Next: %v", err)
		}
		if s == nil {
			return h, samples, mid
		}
		samples = append(samples, s)
	}
}

func readStreamFile(t *testing.T, path string) (*Header, []*Sample, []*Header) {
	t.Helper()
	f, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	return readStream(t, f)
}

// countRecords returns the number of records of each type in a raw stream.
func countRecords(t *testing.T, data []byte) map[string]int {
	t.Helper()
	dec := cbor.NewDecoder(bytes.NewReader(data))
	counts := map[string]int{}
	for {
		var raw cbor.RawMessage
		if err := dec.Decode(&raw); err != nil {
			if errors.Is(err, io.EOF) {
				return counts
			}
			t.Fatal(err)
		}
		var env envelope
		if err := cbor.Unmarshal(raw, &env); err != nil {
			t.Fatal(err)
		}
		counts[env.Type]++
	}
}

// writeTwoSegments writes a header plus two samples of one tuple, rotates
// with maxFiles 3, then writes a segment-1 header plus one more sample of
// the same tuple. It returns the path and the size of the first segment.
func writeTwoSegments(t *testing.T) (path string, firstSize int64) {
	t.Helper()
	path = filepath.Join(t.TempDir(), "msu.cbor")
	w, err := NewFileWriter(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := w.WriteHeader(&Header{TS: 1, EnvMode: EnvModeNone}); err != nil {
		t.Fatal(err)
	}
	if err := w.WriteSample("A", "cat /x", "", 0, 10, "a", ""); err != nil {
		t.Fatal(err)
	}
	if err := w.WriteSample("A", "cat /x", "", 1, 20, "b", ""); err != nil {
		t.Fatal(err)
	}
	firstSize = w.Size()
	if firstSize <= 0 {
		t.Fatalf("Size() = %d before rotation, want > 0", firstSize)
	}

	if err := w.Rotate(3); err != nil {
		t.Fatalf("Rotate: %v", err)
	}
	if got := w.Size(); got != 0 {
		t.Errorf("Size() = %d after rotation, want 0", got)
	}

	if err := w.WriteHeader(&Header{TS: 2, EnvMode: EnvModeNone, Segment: 1}); err != nil {
		t.Fatal(err)
	}
	if err := w.WriteSample("A", "cat /x", "", 2, 30, "c", ""); err != nil {
		t.Fatal(err)
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return path, firstSize
}

func TestWriterRotate(t *testing.T) {
	p, firstSize := writeTwoSegments(t)

	st, err := os.Stat(p + ".1")
	if err != nil {
		t.Fatal(err)
	}
	if st.Size() != firstSize {
		t.Errorf("%s.1 size = %d, want %d (Size() before rotation)", p, st.Size(), firstSize)
	}

	// The rotated-out file is the complete first segment.
	h, samples, mid := readStreamFile(t, p+".1")
	if h.Segment != 0 {
		t.Errorf("old segment header Segment = %d, want 0", h.Segment)
	}
	if len(mid) != 0 {
		t.Errorf("old segment has %d mid-stream headers, want 0", len(mid))
	}
	if len(samples) != 2 || samples[0].Out != "a" || samples[1].Out != "b" {
		t.Errorf("old segment samples = %+v, want outs a,b", samples)
	}

	// The new file is readable on its own: the dictionary was reset, so
	// the tuple got a fresh SourceDef (otherwise Next fails with an
	// unknown source id).
	h, samples, _ = readStreamFile(t, p)
	if h.Segment != 1 {
		t.Errorf("new segment header Segment = %d, want 1", h.Segment)
	}
	if len(samples) != 1 || samples[0].Cmd != "cat /x" || samples[0].Out != "c" {
		t.Errorf("new segment samples = %+v, want one sample of cat /x with out c", samples)
	}

	data, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	counts := countRecords(t, data)
	if counts[TypeHeader] != 1 || counts[TypeSourceDef] != 1 || counts[TypeSample] != 1 {
		t.Errorf("new segment record counts = %v, want 1 header, 1 src, 1 sample", counts)
	}
}

func TestWriterRotateConcatenated(t *testing.T) {
	p, _ := writeTwoSegments(t)
	old, err := os.ReadFile(p + ".1")
	if err != nil {
		t.Fatal(err)
	}
	cur, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}

	h, samples, mid := readStream(t, bytes.NewReader(append(old, cur...)))
	if h.Segment != 0 {
		t.Errorf("first header Segment = %d, want 0", h.Segment)
	}
	if len(mid) != 1 || mid[0].Segment != 1 {
		t.Fatalf("mid-stream headers = %+v, want exactly one with Segment 1", mid)
	}
	if len(samples) != 3 {
		t.Fatalf("got %d samples, want 3", len(samples))
	}
	for i, want := range []string{"a", "b", "c"} {
		if samples[i].Out != want || samples[i].Cmd != "cat /x" {
			t.Errorf("sample %d = %+v, want cmd cat /x out %q", i, samples[i], want)
		}
	}
}

func TestNewFileWriterSizeFromExisting(t *testing.T) {
	p := filepath.Join(t.TempDir(), "msu.cbor")
	w, err := NewFileWriter(p)
	if err != nil {
		t.Fatal(err)
	}
	if err := w.WriteHeader(&Header{TS: 1, EnvMode: EnvModeNone}); err != nil {
		t.Fatal(err)
	}
	if err := w.WriteSample("B", "cat /y", "", 0, 10, "out", ""); err != nil {
		t.Fatal(err)
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	st, err := os.Stat(p)
	if err != nil {
		t.Fatal(err)
	}
	if w.Size() != st.Size() {
		t.Errorf("Size() = %d after Close, want on-disk size %d", w.Size(), st.Size())
	}

	w2, err := NewFileWriter(p)
	if err != nil {
		t.Fatal(err)
	}
	defer w2.Close()
	if w2.Size() != st.Size() {
		t.Errorf("reopened Size() = %d, want existing size %d", w2.Size(), st.Size())
	}
	if w2.Path() != p {
		t.Errorf("Path() = %q, want %q", w2.Path(), p)
	}
}

func TestRotateNonFileWriter(t *testing.T) {
	var buf bytes.Buffer
	w := NewWriter(&buf)
	if w.Path() != "" {
		t.Errorf("Path() = %q for non-file writer, want empty", w.Path())
	}
	if err := w.Rotate(3); err == nil {
		t.Fatal("Rotate on a non-file Writer succeeded, want error")
	}
	// Still usable afterwards.
	if err := w.WriteHeader(&Header{TS: 1, EnvMode: EnvModeNone}); err != nil {
		t.Fatal(err)
	}
	if err := w.Flush(); err != nil {
		t.Fatal(err)
	}
	if buf.Len() == 0 || int64(buf.Len()) != w.Size() {
		t.Errorf("buffer len = %d, Size() = %d, want equal and > 0", buf.Len(), w.Size())
	}
}

func TestRotateErrorLeavesWriterUsable(t *testing.T) {
	p := filepath.Join(t.TempDir(), "msu.cbor")
	w, err := NewFileWriter(p)
	if err != nil {
		t.Fatal(err)
	}
	if err := w.WriteHeader(&Header{TS: 1, EnvMode: EnvModeNone}); err != nil {
		t.Fatal(err)
	}
	if err := w.WriteSample("A", "cat /x", "", 0, 10, "a", ""); err != nil {
		t.Fatal(err)
	}
	before := w.Size()

	if err := w.Rotate(0); err == nil {
		t.Fatal("Rotate(0) succeeded, want error")
	}
	if w.Size() != before {
		t.Errorf("Size() = %d after failed Rotate, want unchanged %d", w.Size(), before)
	}
	assertMissing(t, p+".1")

	// The dictionary was not reset: the same tuple produces no new SourceDef.
	if err := w.WriteSample("A", "cat /x", "", 1, 20, "b", ""); err != nil {
		t.Fatal(err)
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	counts := countRecords(t, data)
	if counts[TypeHeader] != 1 || counts[TypeSourceDef] != 1 || counts[TypeSample] != 2 {
		t.Errorf("record counts = %v, want 1 header, 1 src, 2 samples", counts)
	}
}
