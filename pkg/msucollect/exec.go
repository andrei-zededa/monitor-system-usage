package msucollect

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strings"
	"time"
)

// readFile reads a file and returns its contents as a string.
// Returns the content and any error.
func readFile(path string) (string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	return strings.TrimRight(string(data), "\n"), nil
}

// runCmd executes a command and returns its stdout as a string.
func runCmd(args []string) (string, error) {
	cmd := exec.Command(args[0], args[1:]...)
	out, err := cmd.Output()
	if err != nil {
		return "", err
	}
	return strings.TrimRight(string(out), "\n"), nil
}

// stderrTailMax bounds how much of a failed command's stderr ends up in
// the error returned by runCmdTimeout.
const stderrTailMax = 300

// errTimedOut is wrapped by the error of a command that was killed because
// it ran into its time limit.
var errTimedOut = errors.New("timed out")

// runCmdTimeout executes a command like runCmd but kills it once timeout
// has elapsed, so that a command waiting on an unresponsive service cannot
// stall the collection loop. On failure the error also carries the last
// line of the command's stderr: for commands such as kubectl the exit
// status alone does not say what went wrong.
func runCmdTimeout(args []string, timeout time.Duration) (string, error) {
	out, err := runCmdOutput(args, timeout)
	if err != nil {
		return "", err
	}
	return out, nil
}

// runCmdOutput is runCmdTimeout for commands whose exit status is not a
// plain success or failure: what the command wrote to stdout is returned
// together with the error.
func runCmdOutput(args []string, timeout time.Duration) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()

	var stderr bytes.Buffer
	cmd := exec.CommandContext(ctx, args[0], args[1:]...)
	cmd.Stderr = &stderr
	// A killed command may leave children holding the output pipes open;
	// do not wait for them.
	cmd.WaitDelay = time.Second

	raw, err := cmd.Output()
	out := strings.TrimRight(string(raw), "\n")
	if err == nil {
		return out, nil
	}
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return out, fmt.Errorf("%w after %s", errTimedOut, timeout)
	}
	if tail := lastLine(stderr.String(), stderrTailMax); tail != "" {
		return out, fmt.Errorf("%w: %s", err, tail)
	}
	return out, err
}

// lastLine returns the last non-empty line of s, cut to at most max bytes.
func lastLine(s string, max int) string {
	lines := strings.Split(strings.TrimSpace(s), "\n")
	line := strings.TrimSpace(lines[len(lines)-1])
	if len(line) > max {
		line = line[:max]
	}
	return line
}

// readFileInNS reads a file inside a network namespace.
func readFileInNS(ns, path string) (string, error) {
	return runCmd([]string{"ip", "netns", "exec", ns, "cat", path})
}

// runCmdInNS executes a command inside a network namespace.
func runCmdInNS(ns string, args []string) (string, error) {
	fullArgs := append([]string{"ip", "netns", "exec", ns}, args...)
	return runCmd(fullArgs)
}
