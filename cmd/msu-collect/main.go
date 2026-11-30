package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"math"
	"net"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msucollect"
	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

var (
	version   = "dev" // version string, should be set at build time.
	commit    = ""    // commit id, should be set at build time.
	buildDate = ""
	builtBy   = ""
	treeState = ""
)

// ipv4List implements flag.Value for a repeatable -ping flag. Each
// occurrence may also hold a comma-separated list.
type ipv4List []net.IP

func (l *ipv4List) String() string {
	s := make([]string, len(*l))
	for i, ip := range *l {
		s[i] = ip.String()
	}
	return strings.Join(s, ",")
}

func (l *ipv4List) Set(v string) error {
	for _, part := range strings.Split(v, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		ip := net.ParseIP(part).To4()
		if ip == nil {
			return fmt.Errorf("%q is not an IPv4 address", part)
		}
		*l = append(*l, ip)
	}
	return nil
}

// byteSize implements flag.Value for -max-size: a byte count with an
// optional k, m or g suffix (1024-based, case-insensitive, optional
// trailing "b"). Zero disables rotation.
type byteSize int64

func (b *byteSize) String() string {
	return strconv.FormatInt(int64(*b), 10)
}

func (b *byteSize) Set(v string) error {
	s := strings.ToLower(strings.TrimSpace(v))
	if s == "" {
		*b = 0
		return nil
	}
	s = strings.TrimSuffix(s, "b")
	mult := int64(1)
	switch {
	case strings.HasSuffix(s, "k"):
		mult, s = 1<<10, strings.TrimSuffix(s, "k")
	case strings.HasSuffix(s, "m"):
		mult, s = 1<<20, strings.TrimSuffix(s, "m")
	case strings.HasSuffix(s, "g"):
		mult, s = 1<<30, strings.TrimSuffix(s, "g")
	}
	n, err := strconv.ParseInt(s, 10, 64)
	if err != nil || n < 0 {
		return fmt.Errorf("%q is not a valid size (use bytes or a k/M/G suffix, e.g. 200M)", v)
	}
	if n > math.MaxInt64/mult {
		return fmt.Errorf("%q is too large", v)
	}
	*b = byteSize(n * mult)
	return nil
}

func main() {
	var (
		interval      = flag.Int("interval", 10, "Collection interval in seconds")
		flushInterval = flag.Int("flush-interval", 6, "Flush to disk every N collection intervals (default: 6 = every 60s at 10s interval)")
		namespaces    = flag.String("n", "", "Comma-separated list of network namespaces")
		outputFile    = flag.String("o", "", "Output file path (default: stdout)")
		showVer       = flag.Bool("version", false, "Show version and exit")
		dumpFile      = flag.String("dump", "", "Dump a CBOR file to human-readable text on stdout")
		includeEnv    = flag.String("include-env", msuformat.EnvModeFiltered,
			"Environment variables to record in header: filtered|all|none")
		pingInterval = flag.Duration("ping-interval", msucollect.DefaultPingInterval,
			"Time between ICMP echo requests sent to each -ping target")
		pingTimeout = flag.Duration("ping-timeout", msucollect.DefaultPingTimeout,
			"Time to wait for an echo reply before counting the request as lost")
	)
	var pingTargets ipv4List
	flag.Var(&pingTargets, "ping",
		"IPv4 address to ping continuously, counters recorded in every B section (repeatable)")
	var maxSize byteSize
	flag.Var(&maxSize, "max-size",
		"Rotate the output file once it reaches this size, e.g. 200M or 2G (0 = never). Requires -o")
	maxFiles := flag.Int("max-files", msucollect.DefaultMaxFiles,
		"Number of output files to keep when rotating, including the current one")
	k3s := flag.Bool("k3s", false,
		"Also collect K3s/Kubernetes, etcd and Longhorn state in every A section (runs kubectl and etcdctl)")
	flag.Parse()

	if *showVer {
		fmt.Printf("msu-collect version %s\n", version)
		_ = commit
		_ = buildDate
		_ = builtBy
		_ = treeState
		return
	}

	if *dumpFile != "" {
		if err := msucollect.Dump(*dumpFile, os.Stdout); err != nil {
			log.Fatal(err)
		}
		return
	}

	var nsList []string
	if *namespaces != "" {
		nsList = strings.Split(*namespaces, ",")
	}

	if *pingInterval <= 0 || *pingTimeout <= 0 {
		log.Fatalf("-ping-interval and -ping-timeout must be positive durations")
	}
	if maxSize > 0 && *outputFile == "" {
		log.Fatalf("-max-size requires -o (stdout cannot be rotated)")
	}
	if *maxFiles < 1 {
		log.Fatalf("-max-files must be >= 1")
	}

	var writer *msuformat.Writer
	if *outputFile != "" {
		var err error
		writer, err = msuformat.NewFileWriter(*outputFile)
		if err != nil {
			log.Fatalf("opening output file: %v", err)
		}
	} else {
		writer = msuformat.NewWriter(os.Stdout)
	}

	ctx, cancel := context.WithCancel(context.Background())
	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	go func() {
		sig := <-sigCh
		fmt.Fprintf(os.Stderr, "received signal %v, shutting down...\n", sig)
		cancel()
	}()

	fmt.Fprintf(os.Stderr, "msu-collect version=%s interval=%ds flush-interval=%d namespaces=%v env=%s ping=%v ping-interval=%s ping-timeout=%s max-size=%d max-files=%d k3s=%v\n",
		version, *interval, *flushInterval, nsList, *includeEnv, pingTargets, *pingInterval, *pingTimeout, maxSize, *maxFiles, *k3s)

	cfg := msucollect.Config{
		Writer:       writer,
		Interval:     time.Duration(*interval) * time.Second,
		FlushEveryN:  *flushInterval,
		Namespaces:   nsList,
		IncludeEnv:   *includeEnv,
		Version:      version,
		PingTargets:  pingTargets,
		PingInterval: *pingInterval,
		PingTimeout:  *pingTimeout,
		MaxSize:      int64(maxSize),
		MaxFiles:     *maxFiles,
		K3s:          *k3s,
	}
	if err := msucollect.Run(ctx, cfg); err != nil {
		log.Fatal(err)
	}

	if err := writer.Close(); err != nil {
		log.Printf("warning: close failed: %v", err)
	}
}
