package msuformat

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"strconv"

	"github.com/fxamacker/cbor/v2"
)

// sourceKey uniquely identifies a (Section, Cmd, NS) tuple for dictionary
// lookups. NS is part of the key so the same command in different network
// namespaces gets distinct IDs.
type sourceKey struct {
	Section, Cmd, NS string
}

// Writer writes CBOR-encoded records to a buffered output. It owns the
// source dictionary: the first time a given (section, cmd, ns) tuple is
// used with WriteSample, a SourceDef record is emitted inline just
// before the Sample that references it. This keeps the stream valid at
// every record boundary — a truncated tail never leaves a dangling ID.
type Writer struct {
	bw  *bufio.Writer
	f   *os.File // non-nil only when created via NewFileWriter
	enc cbor.EncMode

	path    string // output path; "" when not file-backed
	written int64  // bytes accepted for the current file (see Size)

	srcs   map[sourceKey]uint16
	nextID uint16
}

func newWriter(w io.Writer) *Writer {
	em, _ := cbor.CoreDetEncOptions().EncMode()
	return &Writer{
		bw:   bufio.NewWriterSize(w, 64*1024),
		enc:  em,
		srcs: make(map[sourceKey]uint16),
	}
}

// NewWriter creates a Writer that writes to w (e.g. os.Stdout).
func NewWriter(w io.Writer) *Writer {
	return newWriter(w)
}

// openAppend opens path for appending, creating it if needed, and returns
// the file together with its current size.
func openAppend(path string) (*os.File, int64, error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return nil, 0, err
	}
	st, err := f.Stat()
	if err != nil {
		_ = f.Close()
		return nil, 0, err
	}
	return f, st.Size(), nil
}

// NewFileWriter creates a Writer backed by the given file path (append mode).
func NewFileWriter(path string) (*Writer, error) {
	f, size, err := openAppend(path)
	if err != nil {
		return nil, err
	}
	wr := newWriter(f)
	wr.f = f
	wr.path = path
	wr.written = size
	return wr, nil
}

// Path returns the output file path, or "" when the Writer is not
// file-backed.
func (w *Writer) Path() string {
	return w.path
}

// Size returns the number of bytes accepted for the current output file:
// whatever the file already held when it was opened plus everything
// written since, including data still in the buffer. For a file-backed
// Writer this equals the on-disk size right after Flush. It is a plain
// counter, not a stat call.
func (w *Writer) Size() int64 {
	return w.written
}

// write hands data to the buffer and accounts for it in Size.
func (w *Writer) write(data []byte) error {
	n, err := w.bw.Write(data)
	w.written += int64(n)
	return err
}

// WriteHeader writes the Header record. Must be called exactly once per
// output file, before any WriteSample call — i.e. once at the start and
// again after every Rotate.
func (w *Writer) WriteHeader(h *Header) error {
	h.V = FormatVersion
	h.Type = TypeHeader
	data, err := w.enc.Marshal(h)
	if err != nil {
		return err
	}
	return w.write(data)
}

// WriteSample writes one sample. On first use of a given (section, cmd,
// ns) tuple, a SourceDef record is emitted before the Sample.
func (w *Writer) WriteSample(section, cmd, ns string, seq, tsNanos int64, out, errStr string) error {
	key := sourceKey{Section: section, Cmd: cmd, NS: ns}
	id, ok := w.srcs[key]
	if !ok {
		id = w.nextID
		w.nextID++
		w.srcs[key] = id

		def := &SourceDef{
			V:       FormatVersion,
			Type:    TypeSourceDef,
			ID:      id,
			Section: section,
			Cmd:     cmd,
			NS:      ns,
		}
		data, err := w.enc.Marshal(def)
		if err != nil {
			return err
		}
		if err := w.write(data); err != nil {
			return err
		}
	}

	s := &Sample{
		V:     FormatVersion,
		Type:  TypeSample,
		TS:    tsNanos,
		Seq:   seq,
		SrcID: id,
		Out:   out,
		Err:   errStr,
	}
	data, err := w.enc.Marshal(s)
	if err != nil {
		return err
	}
	return w.write(data)
}

// Flush flushes the buffer and fsyncs the underlying file (if file-backed).
func (w *Writer) Flush() error {
	if err := w.bw.Flush(); err != nil {
		return err
	}
	if w.f != nil {
		return w.f.Sync()
	}
	return nil
}

// Close flushes and closes the underlying file (if file-backed).
func (w *Writer) Close() error {
	if err := w.Flush(); err != nil {
		return err
	}
	if w.f != nil {
		return w.f.Close()
	}
	return nil
}

// numbered returns the rotated file name for index i: path itself for
// i == 0, otherwise "<path>.<i>".
func numbered(path string, i int) string {
	if i == 0 {
		return path
	}
	return path + "." + strconv.Itoa(i)
}

// rotateFiles shifts the numbered files behind path up by one so that
// path can be recreated empty: "<path>.<maxFiles-2>" becomes
// "<path>.<maxFiles-1>", ..., "<path>.1" becomes "<path>.2", and "<path>"
// becomes "<path>.1". Each rename atomically replaces its target, so the
// previous "<path>.<maxFiles-1>" (the oldest file) is dropped without a
// separate remove. Missing files are skipped, which also makes a retry
// after a partially failed shuffle safe. With maxFiles == 1 the current
// file is simply removed. Files numbered maxFiles or higher, left over
// from an earlier run with a larger maxFiles, are not touched.
func rotateFiles(path string, maxFiles int) error {
	if maxFiles < 1 {
		return fmt.Errorf("maxFiles must be >= 1, got %d", maxFiles)
	}
	if maxFiles == 1 {
		if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return err
		}
		return nil
	}
	for i := maxFiles - 1; i >= 1; i-- {
		err := os.Rename(numbered(path, i-1), numbered(path, i))
		if err != nil && !errors.Is(err, fs.ErrNotExist) {
			return err
		}
	}
	return nil
}

// Rotate closes the current output file and starts a new, empty one at
// the same path, logrotate-style: the current file becomes "<path>.1",
// "<path>.1" becomes "<path>.2", and so on, keeping at most maxFiles
// files in total including the new current one (maxFiles == 1 just
// discards the current file). The source dictionary is reset, so the
// caller must write a new Header next; every source used afterwards gets
// a fresh SourceDef in the new file, which keeps each file self-contained.
// Resetting the dictionary also restarts the uint16 ID counter, which
// would otherwise wrap after 65536 distinct sources in one file.
//
// Rotate flushes and fsyncs before touching any file and only switches to
// the new file once it is open. If it returns an error the Writer is
// unchanged and still usable. It is an error to call Rotate on a Writer
// that is not file-backed.
func (w *Writer) Rotate(maxFiles int) error {
	if w.f == nil {
		return errors.New("msuformat: Rotate requires a file-backed Writer")
	}
	if err := w.Flush(); err != nil {
		return fmt.Errorf("flushing before rotation: %w", err)
	}
	if err := rotateFiles(w.path, maxFiles); err != nil {
		return fmt.Errorf("rotating %s: %w", w.path, err)
	}
	f, size, err := openAppend(w.path)
	if err != nil {
		return fmt.Errorf("reopening %s: %w", w.path, err)
	}

	old := w.f
	w.f = f
	w.bw.Reset(f) // safe: the buffer was flushed above
	w.written = size
	w.srcs = make(map[sourceKey]uint16)
	w.nextID = 0
	_ = old.Close() // its data is already flushed and synced; nothing left to report
	return nil
}
