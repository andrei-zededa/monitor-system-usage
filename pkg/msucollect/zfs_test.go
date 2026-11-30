package msucollect

import (
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

// fakeKstat builds a /proc/spl/kstat/zfs look-alike: the module-wide files
// plus one directory per pool.
func fakeKstat(t *testing.T, pools map[string][]string) string {
	t.Helper()
	root := t.TempDir()
	touch := func(rel string) {
		p := filepath.Join(root, rel)
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte("x\n"), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for _, f := range []string{"abdstats", "arcstats", "dbufstats", "dmu_tx", "zil", "zfetchstats"} {
		touch(f)
	}
	for pool, files := range pools {
		for _, f := range files {
			touch(filepath.Join(pool, f))
		}
	}
	return root
}

func TestDiscoverZFSPoolsIn(t *testing.T) {
	// The module is loaded but no pool is imported: only module-wide files.
	if got := discoverZFSPoolsIn(fakeKstat(t, nil)); len(got) != 0 {
		t.Errorf("no pools: got %v", got)
	}
	// The module is not loaded at all.
	if got := discoverZFSPoolsIn(filepath.Join(t.TempDir(), "missing")); got != nil {
		t.Errorf("missing kstat dir: got %v, want nil", got)
	}
	root := fakeKstat(t, map[string][]string{"tank": {"state"}, "persist": {"state"}})
	if got, want := discoverZFSPoolsIn(root), []string{"persist", "tank"}; !reflect.DeepEqual(got, want) {
		t.Errorf("pools = %v, want %v", got, want)
	}
}

func TestDiscoverZFSKstatFiles(t *testing.T) {
	root := fakeKstat(t, map[string][]string{
		"persist": {"state", "iostats", "txgs", "multihost", "guid", "objset-0x36", "objset-0x1b3", "dmu_tx_assign"},
	})
	b, a := discoverZFSKstatFiles(root, []string{"persist"})

	j := func(parts ...string) string { return filepath.Join(append([]string{root}, parts...)...) }
	wantB := []string{
		j("arcstats"), j("zil"), j("dmu_tx"),
		j("persist", "state"), j("persist", "iostats"),
		j("persist", "objset-0x1b3"), j("persist", "objset-0x36"),
	}
	wantA := []string{j("persist", "txgs")}
	if !reflect.DeepEqual(b, wantB) {
		t.Errorf("B files = %v\nwant      %v", b, wantB)
	}
	if !reflect.DeepEqual(a, wantA) {
		t.Errorf("A files = %v, want %v", a, wantA)
	}

	// Without a pool nothing is read, not even the module-wide files.
	if b, a := discoverZFSKstatFiles(root, nil); b != nil || a != nil {
		t.Errorf("no pools: got B %v, A %v, want nothing", b, a)
	}
}

func TestZpoolPrefix(t *testing.T) {
	has := func(paths ...string) func(string) bool {
		return func(p string) bool {
			for _, x := range paths {
				if x == p {
					return true
				}
			}
			return false
		}
	}
	roots := []string{"/hostfs"}
	tests := []struct {
		name   string
		inPath []string
		files  []string
		want   []string
	}{
		{"zpool in PATH", []string{"zpool", "eve"}, []string{"/hostfs/usr/sbin/zpool"}, []string{"zpool"}},
		{"EVE-OS debug container", []string{"eve"}, []string{"/hostfs/usr/sbin/zpool"}, []string{"chroot", "/hostfs", "zpool"}},
		{"host root with /sbin", nil, []string{"/hostfs/sbin/zpool"}, []string{"chroot", "/hostfs", "zpool"}},
		{"only the eve helper", []string{"eve"}, nil, []string{"eve", "exec", "pillar", "zpool"}},
		{"nothing", nil, nil, []string{"zpool"}},
	}
	for _, tc := range tests {
		got := zpoolPrefix(fakeLookPath(tc.inPath...), has(tc.files...), roots)
		if !reflect.DeepEqual(got, tc.want) {
			t.Errorf("%s: zpoolPrefix = %v, want %v", tc.name, got, tc.want)
		}
	}
}

func TestZpoolSources(t *testing.T) {
	prefix := []string{"chroot", "/hostfs", "zpool"}
	sources := zpoolSources(prefix)
	if len(sources) != len(zpoolCmds) {
		t.Fatalf("%d sources, want %d", len(sources), len(zpoolCmds))
	}
	seen := map[string]bool{}
	for i, src := range sources {
		if src.Section != "A" || src.Type != "exec" || src.Timeout != zfsCmdTimeout {
			t.Errorf("%q: section/type/timeout = %s/%s/%s, want A/exec/%s",
				src.Cmd, src.Section, src.Type, src.Timeout, zfsCmdTimeout)
		}
		if want := "zpool " + strings.Join(zpoolCmds[i], " "); src.Cmd != want {
			t.Errorf("Cmd = %q, want %q (no access prefix)", src.Cmd, want)
		}
		if want := append(append([]string{}, prefix...), zpoolCmds[i]...); !reflect.DeepEqual(src.Args, want) {
			t.Errorf("%q: Args = %v, want %v", src.Cmd, src.Args, want)
		}
		if seen[src.Cmd] {
			t.Errorf("duplicate Cmd %q", src.Cmd)
		}
		seen[src.Cmd] = true
	}
	if zfsSlowFailure >= zfsCmdTimeout {
		t.Errorf("zfsSlowFailure (%s) must be below zfsCmdTimeout (%s)", zfsSlowFailure, zfsCmdTimeout)
	}
}

func TestZFSNothingCollectedWithoutPools(t *testing.T) {
	c, w, p := newTestCollector(t)
	if err := c.WriteHeader(); err != nil {
		t.Fatal(err)
	}
	// As after a discovery on a system without an imported pool.
	c.zfsPools, c.zfsBFiles, c.zfsAFiles = nil, nil, nil
	c.collectZFSASection(1)
	c.collectAll(zfsBSources(c.zfsBFiles), 1)
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	if _, samples := readSegment(t, p); len(samples) != 0 {
		t.Errorf("%d samples written without a pool, want 0", len(samples))
	}
}

func TestZFSBSources(t *testing.T) {
	sources := zfsBSources([]string{"/proc/spl/kstat/zfs/arcstats", "/proc/spl/kstat/zfs/persist/objset-0x36"})
	want := []string{"cat /proc/spl/kstat/zfs/arcstats", "cat /proc/spl/kstat/zfs/persist/objset-0x36"}
	for i, s := range sources {
		if s.Cmd != want[i] || s.Section != "B" || s.Type != "file" {
			t.Errorf("source %d = %q %s/%s, want %q B/file", i, s.Cmd, s.Section, s.Type, want[i])
		}
	}
}

// TestZFSLive shows what is collected on a real system with a pool:
//
//	CGO_ENABLED=0 go test -c -o msucollect.test ./pkg/msucollect
//	MSU_ZFS_LIVE=1 ./msucollect.test -test.run TestZFSLive -test.v
func TestZFSLive(t *testing.T) {
	if os.Getenv("MSU_ZFS_LIVE") == "" {
		t.Skip("set MSU_ZFS_LIVE=1 on a system with an imported ZFS pool")
	}
	pools := discoverZFSPools()
	if len(pools) == 0 {
		t.Fatalf("no pool found under %s", zfsKstatDir)
	}
	t.Logf("pools: %v", pools)
	bFiles, aFiles := discoverZFSKstatFiles(zfsKstatDir, pools)
	c, _, _ := newTestCollector(t)
	for sec, files := range map[string][]string{"B": bFiles, "A": aFiles} {
		for _, f := range files {
			out, errMsg := c.runSource(fileSource(sec, f))
			if errMsg != "" || out == "" {
				t.Errorf("[%s] %s: err=%q, %d bytes", sec, f, errMsg, len(out))
				continue
			}
			t.Logf("[%s] %-52s %6d bytes %4d lines", sec, f, len(out), strings.Count(out, "\n")+1)
		}
	}
	prefix := zpoolPrefix(exec.LookPath, fileExists, zfsHostRoots)
	t.Logf("zpool is run as: %s", strings.Join(prefix, " "))
	for _, src := range zpoolSources(prefix) {
		start := time.Now()
		out, errMsg := c.runSource(src)
		elapsed := time.Since(start).Round(time.Millisecond)
		if errMsg != "" || out == "" {
			t.Errorf("%s: failed after %s: %q", src.Cmd, elapsed, errMsg)
			continue
		}
		t.Logf("[A] %-30s %7s %6d bytes %4d lines\n%s", src.Cmd, elapsed, len(out), strings.Count(out, "\n")+1, out)
	}
}
