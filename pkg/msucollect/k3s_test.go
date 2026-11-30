package msucollect

import (
	"errors"
	"os"
	"os/exec"
	"reflect"
	"strings"
	"testing"
	"time"
)

// fakeLookPath returns a lookPath function that only finds the given tools.
func fakeLookPath(present ...string) func(string) (string, error) {
	return func(name string) (string, error) {
		for _, p := range present {
			if p == name {
				return "/usr/bin/" + name, nil
			}
		}
		return "", errors.New("not found")
	}
}

func TestK3sToolPrefix(t *testing.T) {
	tests := []struct {
		name    string
		present []string
		tool    string
		want    []string
	}{
		{"kubectl in PATH", []string{"kubectl", "k3s", "eve"}, "kubectl", []string{"kubectl"}},
		{"only k3s", []string{"k3s"}, "kubectl", []string{"k3s", "kubectl"}},
		{"k3s wins over eve", []string{"k3s", "eve"}, "kubectl", []string{"k3s", "kubectl"}},
		{"EVE-OS debug container", []string{"eve"}, "kubectl", []string{"eve", "exec", "kube", "kubectl"}},
		{"nothing", nil, "kubectl", []string{"kubectl"}},
		{"etcdctl in PATH", []string{"etcdctl", "eve"}, "etcdctl", []string{"etcdctl"}},
		{"etcdctl is not a k3s subcommand", []string{"k3s"}, "etcdctl", []string{"etcdctl"}},
		{"etcdctl on EVE-OS", []string{"eve"}, "etcdctl", []string{"eve", "exec", "kube", "etcdctl"}},
	}
	for _, tc := range tests {
		got := k3sToolPrefix(tc.tool, fakeLookPath(tc.present...))
		if !reflect.DeepEqual(got, tc.want) {
			t.Errorf("%s: k3sToolPrefix(%q) = %v, want %v", tc.name, tc.tool, got, tc.want)
		}
	}
}

func TestK3sSources(t *testing.T) {
	for _, env := range [][]string{{"kubectl", "etcdctl"}, {"k3s"}, {"eve"}, nil} {
		sources := k3sSources(fakeLookPath(env...))
		if want := len(k3sKubectlCmds) + len(k3sEtcdctlCmds); len(sources) != want {
			t.Fatalf("env %v: %d sources, want %d", env, len(sources), want)
		}

		seen := map[string]bool{}
		for _, src := range sources {
			if src.Section != "A" || src.Type != "exec" || src.NS != "" {
				t.Errorf("env %v: %q: section/type/ns = %q/%q/%q, want A/exec/\"\"",
					env, src.Cmd, src.Section, src.Type, src.NS)
			}
			if src.Timeout != k3sCmdTimeout {
				t.Errorf("env %v: %q: Timeout = %s, want %s", env, src.Cmd, src.Timeout, k3sCmdTimeout)
			}
			if seen[src.Cmd] {
				t.Errorf("env %v: duplicate Cmd %q", env, src.Cmd)
			}
			seen[src.Cmd] = true

			// Cmd is the environment-independent command: no access
			// prefix, no timeout or TLS flags.
			tool, _, _ := strings.Cut(src.Cmd, " ")
			if tool != "kubectl" && tool != "etcdctl" {
				t.Errorf("env %v: Cmd %q does not start with kubectl or etcdctl", env, src.Cmd)
			}
			for _, leak := range []string{"eve exec", "k3s kubectl", "--request-timeout", "--cacert"} {
				if strings.Contains(src.Cmd, leak) {
					t.Errorf("env %v: Cmd %q contains %q", env, src.Cmd, leak)
				}
			}

			prefix := k3sToolPrefix(tool, fakeLookPath(env...))
			if len(src.Args) <= len(prefix) || !reflect.DeepEqual(src.Args[:len(prefix)], prefix) {
				t.Errorf("env %v: %q: Args %v do not start with prefix %v", env, src.Cmd, src.Args, prefix)
			}
			joined := strings.Join(src.Args, " ")
			switch tool {
			case "kubectl":
				if !strings.Contains(joined, "--request-timeout="+k3sRequestTimeout) {
					t.Errorf("env %v: %q: Args %v lack --request-timeout", env, src.Cmd, src.Args)
				}
			case "etcdctl":
				if !strings.Contains(joined, "--cacert="+k3sEtcdTLSDir+"/server-ca.crt") {
					t.Errorf("env %v: %q: Args %v lack the k3s etcd client TLS flags", env, src.Cmd, src.Args)
				}
			}
			// The logical arguments close the real command line unchanged.
			if rest := strings.TrimPrefix(src.Cmd, tool+" "); !strings.HasSuffix(joined, rest) {
				t.Errorf("env %v: Args %v do not end with %q", env, src.Args, rest)
			}
		}
	}
}

// The request timeout must fire before the hard kill, and a command that
// ran into either must count as a slow failure.
func TestK3sTimeoutOrdering(t *testing.T) {
	req, err := time.ParseDuration(k3sRequestTimeout)
	if err != nil {
		t.Fatalf("k3sRequestTimeout %q: %v", k3sRequestTimeout, err)
	}
	if !(k3sSlowFailure < req && req < k3sCmdTimeout) {
		t.Errorf("want k3sSlowFailure (%s) < k3sRequestTimeout (%s) < k3sCmdTimeout (%s)",
			k3sSlowFailure, req, k3sCmdTimeout)
	}
}

func shSource(cmd, script string, timeout time.Duration) Source {
	return Source{Cmd: cmd, Section: "A", Type: "exec", Args: []string{"sh", "-c", script}, Timeout: timeout}
}

func TestCollectGuardedSkipsAfterSlowFailure(t *testing.T) {
	c, w, p := newTestCollector(t)
	if err := c.WriteHeader(); err != nil {
		t.Fatal(err)
	}

	sources := []Source{
		shSource("ok", "echo fine", time.Minute),
		shSource("fast-fail", "echo nope >&2; exit 3", time.Minute),
		shSource("still-runs", "echo after-fast-failure", time.Minute),
		shSource("slow-fail", "sleep 0.3; exit 1", time.Minute),
		shSource("skipped-1", "echo must-not-run", time.Minute),
		shSource("skipped-2", "echo must-not-run", time.Minute),
	}
	c.collectGuarded(sources, 7, 200*time.Millisecond)
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}

	_, samples := readSegment(t, p)
	if len(samples) != len(sources) {
		t.Fatalf("%d samples, want %d (one per source, skipped ones included)", len(samples), len(sources))
	}
	for i, s := range samples {
		if s.Cmd != sources[i].Cmd || s.Section != "A" || s.Seq != 7 {
			t.Errorf("sample %d = %q/%s/seq %d, want %q/A/seq 7", i, s.Cmd, s.Section, s.Seq, sources[i].Cmd)
		}
	}

	if samples[0].Out != "fine" || samples[0].Err != "" {
		t.Errorf("ok: out=%q err=%q, want out \"fine\" and no error", samples[0].Out, samples[0].Err)
	}
	// A fast failure is recorded with the reason from stderr and does not
	// stop the sources that follow.
	if !strings.Contains(samples[1].Err, "exit status 3") || !strings.Contains(samples[1].Err, "nope") {
		t.Errorf("fast-fail: err=%q, want exit status and stderr line", samples[1].Err)
	}
	if samples[2].Out != "after-fast-failure" || samples[2].Err != "" {
		t.Errorf("still-runs: out=%q err=%q, want it to have run", samples[2].Out, samples[2].Err)
	}
	if samples[3].Err == "" {
		t.Errorf("slow-fail: no error recorded")
	}
	for _, s := range samples[4:] {
		if s.Out != "" || !strings.HasPrefix(s.Err, "skipped: ") || !strings.Contains(s.Err, `"slow-fail"`) {
			t.Errorf("%s: out=%q err=%q, want empty output and a skipped error naming slow-fail",
				s.Cmd, s.Out, s.Err)
		}
	}
}

func TestRunCmdTimeout(t *testing.T) {
	out, err := runCmdTimeout([]string{"sh", "-c", "echo hello; echo noise >&2"}, time.Minute)
	if err != nil || out != "hello" {
		t.Errorf("success: out=%q err=%v, want \"hello\" and no error", out, err)
	}

	start := time.Now()
	out, err = runCmdTimeout([]string{"sleep", "30"}, 150*time.Millisecond)
	if err == nil || !strings.Contains(err.Error(), "timed out") {
		t.Errorf("timeout: err=%v, want a timed out error", err)
	}
	if out != "" {
		t.Errorf("timeout: out=%q, want empty", out)
	}
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Errorf("timeout: returned after %s, the command was not killed", elapsed)
	}

	// The reason is the last line of stderr, bounded in length.
	_, err = runCmdTimeout([]string{"sh", "-c",
		"echo first >&2; printf '%0500d\\n' 0 >&2; exit 1"}, time.Minute)
	if err == nil || !strings.Contains(err.Error(), "exit status 1") {
		t.Fatalf("failure: err=%v, want exit status 1", err)
	}
	if strings.Contains(err.Error(), "first") {
		t.Errorf("failure: err=%q, want only the last stderr line", err)
	}
	if n := len(err.Error()); n > stderrTailMax+len("exit status 1: ") {
		t.Errorf("failure: error is %d bytes, want stderr cut to %d", n, stderrTailMax)
	}

	if _, err = runCmdTimeout([]string{"/nonexistent/msu-test-binary"}, time.Minute); err == nil {
		t.Errorf("missing binary: no error")
	}
}

func TestRunEnablesK3s(t *testing.T) {
	c, _, _ := newTestCollector(t)
	if c.k3s {
		t.Fatal("k3s sources enabled by default")
	}
	c.EnableK3s()
	if !c.k3s {
		t.Error("EnableK3s did not enable the k3s sources")
	}
}

// TestK3sLive runs every -k3s command for real. It needs a K3s server node
// and is therefore opt-in:
//
//	CGO_ENABLED=0 go test -c -o msucollect.test ./pkg/msucollect
//	# copy msucollect.test to the node (on EVE-OS: into the debug container)
//	MSU_K3S_LIVE=1 ./msucollect.test -test.run TestK3sLive -test.v
func TestK3sLive(t *testing.T) {
	if os.Getenv("MSU_K3S_LIVE") == "" {
		t.Skip("set MSU_K3S_LIVE=1 on a K3s server node to run the -k3s commands for real")
	}
	c, _, _ := newTestCollector(t)
	for _, src := range k3sSources(exec.LookPath) {
		start := time.Now()
		out, errMsg := c.runSource(src)
		elapsed := time.Since(start).Round(time.Millisecond)
		if errMsg != "" {
			t.Errorf("%s: failed after %s: %s\n  ran: %s", src.Cmd, elapsed, errMsg, strings.Join(src.Args, " "))
			continue
		}
		if out == "" {
			t.Errorf("%s: empty output", src.Cmd)
		}
		t.Logf("%-60.60s %7s %7d bytes %5d lines", src.Cmd, elapsed, len(out), strings.Count(out, "\n")+1)
	}
}
