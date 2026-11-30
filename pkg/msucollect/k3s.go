package msucollect

import (
	"fmt"
	"log"
	"os/exec"
	"strings"
	"time"

	"github.com/andrei-zededa/monitor-system-usage/pkg/msuformat"
)

// Limits for the -k3s commands. Unlike every other A-section source these
// talk to a network service (the Kubernetes API server, etcd), so they can
// stall, and a stalled command stalls the whole collection loop.
const (
	// k3sRequestTimeout is handed to kubectl as --request-timeout.
	k3sRequestTimeout = "10s"

	// k3sCmdTimeout is the hard limit after which a -k3s command is killed.
	// It is deliberately above k3sRequestTimeout so that kubectl normally
	// gets to report its own, more descriptive, timeout error.
	k3sCmdTimeout = 15 * time.Second

	// k3sSlowFailure trips the per-section circuit breaker: once a -k3s
	// command has failed after running at least this long (i.e. it did not
	// fail fast), the remaining -k3s commands of the same A section are not
	// run. This keeps an unreachable API server from adding more than one
	// timeout to an A section.
	k3sSlowFailure = 5 * time.Second
)

// k3sEtcdTLSDir is where k3s keeps the client certificate for its embedded
// etcd (relative to the default --data-dir).
const k3sEtcdTLSDir = "/var/lib/rancher/k3s/server/tls/etcd"

// k3sKubectlCmds are the kubectl invocations made in every A section when
// -k3s is enabled, given as the arguments that follow "kubectl".
//
// Starting kubectl is what costs (CPU and transient memory), far more than
// what a single invocation asks for, so related resource types share one
// invocation. A multi-type "get" fails as a whole when one of the types is
// unknown to the API server, which is why types are only grouped within
// the component that defines them (core, KubeVirt, Longhorn): a cluster
// without KubeVirt or Longhorn loses just that sample.
//
// The selection follows what EVE-K itself looks at (pkg/kube readiness
// checks, the kube section of collect-info.sh) and what diagnosing Longhorn
// scheduling problems needed in practice: Longhorn node/disk space and
// scheduling state, volume/engine/replica state, the Longhorn settings,
// storage classes, PVCs and attach failures reported as events.
var k3sKubectlCmds = [][]string{
	// Cluster and workload state.
	{"get", "nodes", "-o", "wide"},
	{"get", "pods", "-A", "-o", "wide"},
	{"get", "daemonsets,deployments,replicasets", "-A", "-o", "wide"},

	// Storage objects.
	{"get", "pvc,pv,sc,volumeattachments", "-A", "-o", "wide"},

	// Events, without the "Normal" ones: the API server keeps events around
	// and the full list is re-read on every pass, so the chatty Normal
	// events of healthy controllers would dominate the whole capture.
	{"get", "events", "-A", "--field-selector", "type!=Normal", "--sort-by=.lastTimestamp"},

	// Resource usage as seen by the metrics API.
	{"top", "node"},
	{"top", "pod", "-A", "--sum"},

	// API server readiness, which includes its view of etcd.
	{"get", "--raw", "/readyz?verbose"},

	// KubeVirt.
	{"get", "vmi,vmirs", "-A", "-o", "wide"},

	// Longhorn. The yaml form of nodes.longhorn.io carries the per-disk
	// storageAvailable / storageScheduled / storageReserved / storageMaximum
	// values and the scheduling conditions, which the table form omits.
	{"-n", "longhorn-system", "get",
		"nodes.longhorn.io,volumes.longhorn.io,engines.longhorn.io,replicas.longhorn.io,instancemanagers.longhorn.io,settings.longhorn.io",
		"-o", "wide"},
	{"-n", "longhorn-system", "get", "nodes.longhorn.io", "-o", "yaml"},
}

// k3sEtcdctlCmds are the etcdctl invocations made in every A section when
// -k3s is enabled, given as the arguments that follow "etcdctl".
var k3sEtcdctlCmds = [][]string{
	// DB size, leader, raft term/index per member.
	{"endpoint", "status", "--cluster", "-w", "table"},
	// Round-trip time of a quorum read per member.
	{"endpoint", "health", "--cluster"},
}

// k3sToolPrefix returns the command prefix that runs tool ("kubectl" or
// "etcdctl") in the current environment:
//
//   - the tool itself when it is in PATH (a regular K3s/Kubernetes host);
//   - "k3s kubectl" when only the k3s multicall binary is in PATH;
//   - "eve exec kube <tool>" inside the EVE-OS debug container, where the
//     tools live in the kube service container;
//   - the bare tool name otherwise, so that the resulting "executable file
//     not found" error is recorded in the samples like any other failure.
func k3sToolPrefix(tool string, lookPath func(string) (string, error)) []string {
	if _, err := lookPath(tool); err == nil {
		return []string{tool}
	}
	if tool == "kubectl" {
		if _, err := lookPath("k3s"); err == nil {
			return []string{"k3s", "kubectl"}
		}
	}
	if _, err := lookPath("eve"); err == nil {
		return []string{"eve", "exec", "kube", tool}
	}
	return []string{tool}
}

// k3sSources returns the A-section sources of the -k3s option.
//
// Cmd is the plain "kubectl ..." / "etcdctl ..." command, identical in every
// environment, so captures taken on EVE-OS and on a regular K3s host can be
// queried the same way. The prefix needed to reach the tool and the
// timeout / TLS flags only appear in Args.
func k3sSources(lookPath func(string) (string, error)) []Source {
	kubectl := k3sToolPrefix("kubectl", lookPath)
	etcdctl := k3sToolPrefix("etcdctl", lookPath)

	mk := func(tool string, prefix, flags, args []string) Source {
		full := make([]string, 0, len(prefix)+len(flags)+len(args))
		full = append(full, prefix...)
		full = append(full, flags...)
		full = append(full, args...)
		return Source{
			Cmd:     tool + " " + strings.Join(args, " "),
			Section: "A",
			Type:    "exec",
			Args:    full,
			Timeout: k3sCmdTimeout,
		}
	}

	kubectlFlags := []string{"--request-timeout=" + k3sRequestTimeout}
	etcdctlFlags := []string{
		"--cacert=" + k3sEtcdTLSDir + "/server-ca.crt",
		"--cert=" + k3sEtcdTLSDir + "/client.crt",
		"--key=" + k3sEtcdTLSDir + "/client.key",
	}

	sources := make([]Source, 0, len(k3sKubectlCmds)+len(k3sEtcdctlCmds))
	for _, args := range k3sKubectlCmds {
		sources = append(sources, mk("kubectl", kubectl, kubectlFlags, args))
	}
	for _, args := range k3sEtcdctlCmds {
		sources = append(sources, mk("etcdctl", etcdctl, etcdctlFlags, args))
	}
	return sources
}

// EnableK3s makes every A section also collect the K3s / Kubernetes, etcd
// and Longhorn state listed in k3sKubectlCmds and k3sEtcdctlCmds. Must be
// called before Run.
func (c *Collector) EnableK3s() {
	c.k3s = true
}

// collectK3s collects the -k3s sources of one A section.
func (c *Collector) collectK3s(seq int64) {
	c.collectGuarded(k3sSources(exec.LookPath), seq, k3sSlowFailure)
}

// collectGuarded collects sources sequentially like collectAll, with a
// circuit breaker: after a source has failed having run for slowFailure or
// longer, the remaining sources are not run. They are still written, with
// an error naming the source that tripped the breaker, so every A section
// carries a sample for each of them.
func (c *Collector) collectGuarded(sources []Source, seq int64, slowFailure time.Duration) {
	skipReason := ""
	for _, src := range sources {
		var out, errMsg string
		if skipReason != "" {
			errMsg = skipReason
		} else {
			start := time.Now()
			out, errMsg = c.runSource(src)
			if elapsed := time.Since(start); errMsg != "" && elapsed >= slowFailure {
				skipReason = fmt.Sprintf("skipped: %q failed after %s",
					src.Cmd, elapsed.Round(100*time.Millisecond))
			}
		}
		if err := c.writer.WriteSample(src.Section, src.Cmd, src.NS, seq,
			msuformat.NowNanos(), out, errMsg); err != nil {
			log.Printf("warning: failed to write sample for %q: %v", src.Cmd, err)
		}
	}
}
