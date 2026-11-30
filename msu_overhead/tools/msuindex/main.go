// msuindex prints one TSV line per record-relevant event of an MSU CBOR v2
// file, without the (large) sample outputs:
//
//	H  <ts_ns> <segment> <interval_ns> <flush_every_n> <cmdline>
//	S  <ts_ns> <seq> <section> <out_bytes> <err_flag> <cmd>
//
// It is only used offline to line up msu-collect's own section timing with
// the externally sampled resource counters.
package main

import (
	"bufio"
	"fmt"
	"log"
	"os"
	"strings"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

func main() {
	if len(os.Args) != 2 {
		log.Fatalf("usage: %s <file.msu.cbor>", os.Args[0])
	}
	f, err := os.Open(os.Args[1])
	if err != nil {
		log.Fatal(err)
	}
	defer f.Close()

	w := bufio.NewWriterSize(os.Stdout, 1<<20)
	defer w.Flush()

	ph := func(h *msuformat.Header) {
		fmt.Fprintf(w, "H\t%d\t%d\t%d\t%d\t%s\n", h.TS, h.Segment, h.IntervalNS, h.FlushEveryN,
			strings.Join(h.CmdLine, " "))
	}
	r := msuformat.NewReader(f)
	h, err := r.ReadHeader()
	if err != nil {
		log.Fatalf("header: %v", err)
	}
	ph(h)
	r.OnHeader = ph
	for {
		s, err := r.Next()
		if err != nil {
			log.Fatalf("sample: %v", err)
		}
		if s == nil {
			return
		}
		e := 0
		if s.Err != "" {
			e = 1
		}
		fmt.Fprintf(w, "S\t%d\t%d\t%s\t%d\t%d\t%s\n", s.TS, s.Seq, s.Section, len(s.Out), e,
			strings.ReplaceAll(s.Cmd, "\t", " "))
	}
}
