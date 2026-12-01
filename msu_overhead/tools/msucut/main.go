// msucut extracts samples from MSU CBOR v2 files for offline analysis.
//
//	msucut -list file...                 one line per source: section, samples, bytes, cmd
//	msucut [-from T] [-to T] [-match RE] [-sections A,B] file...
//
// Files are read in the order given (oldest first, e.g. msu.cbor.2
// msu.cbor.1 msu.cbor) and may be gzip-compressed (.gz). Matching samples are
// written to stdout as framed records:
//
//	\x1e<ts_ns>\t<seq>\t<section>\t<err flag>\t<len(out)>\t<cmd>\n<out>\n
//
// so that a reader can take the header line and then exactly len(out) bytes.
// -from and -to are RFC 3339 times; -match is a regular expression on cmd.
package main

import (
	"bufio"
	"compress/gzip"
	"flag"
	"fmt"
	"io"
	"log"
	"os"
	"regexp"
	"sort"
	"strings"
	"time"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

type srcStat struct {
	section, cmd string
	n            int
	bytes        int64
	errs         int
	first, last  int64
}

func parseTime(s string) int64 {
	if s == "" {
		return 0
	}
	t, err := time.Parse(time.RFC3339, s)
	if err != nil {
		log.Fatalf("bad time %q: %v", s, err)
	}
	return t.UnixNano()
}

func main() {
	list := flag.Bool("list", false, "list the sources instead of extracting samples")
	from := flag.String("from", "", "only samples at or after this RFC 3339 time")
	to := flag.String("to", "", "only samples before this RFC 3339 time")
	match := flag.String("match", "", "only samples whose cmd matches this regular expression")
	sections := flag.String("sections", "", "comma-separated sections to keep (default: all)")
	flag.Parse()
	if flag.NArg() == 0 {
		log.Fatalf("usage: %s [-list] [-from T] [-to T] [-match RE] [-sections A,B] file...", os.Args[0])
	}
	fromNS, toNS := parseTime(*from), parseTime(*to)
	var re *regexp.Regexp
	if *match != "" {
		re = regexp.MustCompile(*match)
	}
	keep := map[string]bool{}
	for _, s := range strings.Split(*sections, ",") {
		if s != "" {
			keep[s] = true
		}
	}

	w := bufio.NewWriterSize(os.Stdout, 4<<20)
	defer w.Flush()
	stats := map[string]*srcStat{}

	for _, path := range flag.Args() {
		f, err := os.Open(path)
		if err != nil {
			log.Fatal(err)
		}
		var in io.Reader = bufio.NewReaderSize(f, 4<<20)
		if strings.HasSuffix(path, ".gz") {
			gz, err := gzip.NewReader(in)
			if err != nil {
				log.Fatalf("%s: %v", path, err)
			}
			in = gz
		}
		r := msuformat.NewReader(in)
		h, err := r.ReadHeader()
		if err != nil {
			log.Fatalf("%s: header: %v", path, err)
		}
		if *list {
			fmt.Fprintf(os.Stderr, "%s: segment %d from %s host %s msu %s cmdline %s\n", path, h.Segment,
				time.Unix(0, h.TS).UTC().Format(time.RFC3339), h.Hostname, h.MsuVer, strings.Join(h.CmdLine, " "))
		}
		for {
			s, err := r.Next()
			if err != nil {
				log.Fatalf("%s: sample: %v", path, err)
			}
			if s == nil {
				break
			}
			if *list {
				k := s.Section + "\x00" + s.Cmd
				st := stats[k]
				if st == nil {
					st = &srcStat{section: s.Section, cmd: s.Cmd, first: s.TS}
					stats[k] = st
				}
				st.n++
				st.bytes += int64(len(s.Out))
				st.last = s.TS
				if s.Err != "" {
					st.errs++
				}
				continue
			}
			if toNS != 0 && s.TS >= toNS {
				continue
			}
			if s.TS < fromNS {
				continue
			}
			if len(keep) > 0 && !keep[s.Section] {
				continue
			}
			if re != nil && !re.MatchString(s.Cmd) {
				continue
			}
			e := 0
			if s.Err != "" {
				e = 1
			}
			fmt.Fprintf(w, "\x1e%d\t%d\t%s\t%d\t%d\t%s\n", s.TS, s.Seq, s.Section, e, len(s.Out),
				strings.ReplaceAll(strings.ReplaceAll(s.Cmd, "\t", " "), "\n", " "))
			w.WriteString(s.Out)
			w.WriteByte('\n')
		}
		f.Close()
	}

	if *list {
		all := make([]*srcStat, 0, len(stats))
		for _, st := range stats {
			all = append(all, st)
		}
		sort.Slice(all, func(i, j int) bool {
			if all[i].section != all[j].section {
				return all[i].section < all[j].section
			}
			return all[i].bytes > all[j].bytes
		})
		for _, st := range all {
			fmt.Fprintf(w, "%s\t%d\t%d\t%d\t%s\t%s\t%s\n", st.section, st.n, st.bytes, st.errs,
				time.Unix(0, st.first).UTC().Format("01-02T15:04:05"),
				time.Unix(0, st.last).UTC().Format("01-02T15:04:05"), st.cmd)
		}
	}
}
