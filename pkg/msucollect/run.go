package msucollect

import (
	"context"
	"fmt"
	"net"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

// envSecretRe matches environment variable names that commonly hold secrets.
// When IncludeEnv == msuformat.EnvModeFiltered (the default) these are dropped
// before the env map is recorded in the header.
var envSecretRe = regexp.MustCompile(`(?i)(TOKEN|KEY|SECRET|PASS|AUTH|CRED|COOK)`)

// CollectEnv returns the environment to record in the header for the requested
// mode. Mode must be one of the msuformat.EnvMode* constants; an unknown value
// is treated as EnvModeFiltered.
func CollectEnv(mode string) map[string]string {
	if mode == msuformat.EnvModeNone {
		return nil
	}
	raw := os.Environ()
	m := make(map[string]string, len(raw))
	for _, kv := range raw {
		i := strings.IndexByte(kv, '=')
		if i < 0 {
			continue
		}
		k, v := kv[:i], kv[i+1:]
		if mode != msuformat.EnvModeAll && envSecretRe.MatchString(k) {
			continue
		}
		m[k] = v
	}
	return m
}

// DefaultMaxFiles is the number of output files kept, including the
// current one, when rotation is enabled and Config.MaxFiles is zero.
const DefaultMaxFiles = 3

// Config groups every knob the collector needs. Zero values for Interval,
// FlushEveryN, IncludeEnv, Version, CmdLine, and MaxFiles receive sensible
// defaults when Run is called.
type Config struct {
	Writer      *msuformat.Writer
	Interval    time.Duration
	FlushEveryN int
	Namespaces  []string
	IncludeEnv  string
	CmdLine     []string
	Env         map[string]string
	Version     string

	// PingTargets lists IPv4 addresses to probe continuously with ICMP
	// echo requests; each target's counters are recorded in every B
	// section as cmd "ping <ip>". PingInterval and PingTimeout default to
	// DefaultPingInterval and DefaultPingTimeout when zero.
	PingTargets  []net.IP
	PingInterval time.Duration
	PingTimeout  time.Duration

	// K3s additionally collects K3s / Kubernetes, etcd and Longhorn state
	// in every A section by running kubectl and etcdctl (see k3s.go for
	// the command list). Only useful on a K3s node.
	K3s bool

	// MaxSize, when > 0, enables logrotate-style rotation of the output
	// file: once it reaches MaxSize bytes (checked at every A-section
	// boundary) it is renamed to "<path>.1", older files shift to ".2",
	// ".3", ..., and a fresh self-contained file is started at the same
	// path. MaxFiles bounds the total number of files kept, including the
	// current one (0 = DefaultMaxFiles). Requires a Writer created with
	// msuformat.NewFileWriter.
	MaxSize  int64
	MaxFiles int
}

// Run executes the collection loop until ctx is cancelled. It does not close
// cfg.Writer — the caller owns its lifecycle.
func Run(ctx context.Context, cfg Config) error {
	if cfg.Writer == nil {
		return fmt.Errorf("msucollect: Config.Writer is required")
	}
	if cfg.Interval <= 0 {
		cfg.Interval = 10 * time.Second
	}
	if cfg.FlushEveryN < 1 {
		cfg.FlushEveryN = 6
	}
	switch cfg.IncludeEnv {
	case msuformat.EnvModeFiltered, msuformat.EnvModeAll, msuformat.EnvModeNone:
	case "":
		cfg.IncludeEnv = msuformat.EnvModeFiltered
	default:
		return fmt.Errorf("msucollect: invalid IncludeEnv %q (allowed: filtered|all|none)", cfg.IncludeEnv)
	}
	if cfg.Version == "" {
		cfg.Version = "dev"
	}
	if cfg.CmdLine == nil {
		cfg.CmdLine = append([]string(nil), os.Args...)
	}
	if cfg.Env == nil {
		cfg.Env = CollectEnv(cfg.IncludeEnv)
	}
	if cfg.MaxSize < 0 {
		return fmt.Errorf("msucollect: Config.MaxSize must be >= 0, got %d", cfg.MaxSize)
	}
	if cfg.MaxSize > 0 {
		if cfg.Writer.Path() == "" {
			return fmt.Errorf("msucollect: Config.MaxSize requires a file-backed Writer")
		}
		if cfg.MaxFiles == 0 {
			cfg.MaxFiles = DefaultMaxFiles
		}
		if cfg.MaxFiles < 1 {
			return fmt.Errorf("msucollect: Config.MaxFiles must be >= 1, got %d", cfg.MaxFiles)
		}
	}

	c := NewCollector(cfg.Writer, cfg.Interval, cfg.FlushEveryN, cfg.Namespaces,
		cfg.CmdLine, cfg.Env, cfg.IncludeEnv, cfg.Version)
	if cfg.MaxSize > 0 {
		c.SetRotation(cfg.MaxSize, cfg.MaxFiles)
	}
	if cfg.K3s {
		c.EnableK3s()
	}

	for _, ip := range cfg.PingTargets {
		m, err := NewPingMonitor(PingConfig{
			Target:   ip,
			Interval: cfg.PingInterval,
			Timeout:  cfg.PingTimeout,
		})
		if err != nil {
			return fmt.Errorf("msucollect: %w", err)
		}
		c.AddPingMonitor(m)
	}

	stop := make(chan struct{})
	go func() {
		<-ctx.Done()
		close(stop)
	}()

	return c.Run(stop)
}
