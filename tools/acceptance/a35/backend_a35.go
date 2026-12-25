package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// The schedule is a second, independent admission check. The outer runner
// must still bind the exact schedule file, command, receipt and source hashes.
func scheduled(seq int, arm, behavior string, size, clients int) bool {
	groups := []struct {
		size, clients int
		behavior      string
	}{{4096, 1, "reuse"}, {4096, 100, "reuse"}, {65536, 100, "reuse"}, {262144, 100, "reuse"}, {1048576, 100, "reuse"}, {1048576, 100, "slow-reader"}}
	n := 0
	for i, g := range groups {
		order := []string{"direct", "direct", "direct", "pg", "nginx-streaming", "nginx-streaming", "pg", "pg", "nginx-streaming", "direct", "direct", "direct"}
		if i >= 4 {
			order = []string{"direct", "direct", "direct", "pg", "nginx-streaming", "nginx-buffered", "nginx-buffered", "pg", "nginx-streaming", "nginx-streaming", "nginx-buffered", "pg", "direct", "direct", "direct"}
		}
		for _, a := range order {
			n++
			if n == seq {
				return a == arm && g.behavior == behavior && g.size == size && g.clients == clients
			}
		}
	}
	return false
}

func checkExecutionBoundary() {
	if os.Geteuid() == 0 || os.Getegid() == 0 || os.Getpid() != 1 {
		panic("A3.5 needs nonzero mapped UID/GID and isolated PID1")
	}
	r, err := os.ReadFile("/proc/self/status")
	check(err)
	fields := map[string]string{}
	for _, l := range strings.Split(string(r), "\n") {
		a := strings.SplitN(l, ":", 2)
		if len(a) == 2 {
			fields[a[0]] = strings.TrimSpace(a[1])
		}
	}
	for _, k := range []string{"CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"} {
		v, e := strconv.ParseUint(fields[k], 16, 64)
		check(e)
		if v != 0 {
			panic("capability not dropped")
		}
	}
	if fields["NoNewPrivs"] != "1" {
		panic("no-new-privs absent")
	}
	type link struct {
		IfName string `json:"ifname"`
	}
	var links []link
	check(json.Unmarshal([]byte(os.Getenv("O_NET_LINKS")), &links))
	if len(links) != 1 || links[0].IfName != "lo" {
		panic("network is not loopback-only")
	}
	for _, k := range []string{"O_NET_ROUTES4", "O_NET_ROUTES6"} {
		var routes []json.RawMessage
		check(json.Unmarshal([]byte(os.Getenv(k)), &routes))
		if routes == nil || len(routes) != 0 {
			panic("unexpected main route")
		}
	}
}

func wireFraming(resp *http.Response, size int) string {
	if len(resp.TransferEncoding) == 1 && resp.TransferEncoding[0] == "chunked" && resp.ContentLength < 0 {
		return "chunked"
	}
	if len(resp.TransferEncoding) == 0 && resp.ContentLength == int64(size) {
		return "content-length"
	}
	if len(resp.TransferEncoding) == 0 && resp.ContentLength < 0 && resp.Close {
		return "close-delimited"
	}
	return "other"
}
func wireAudit(all []samples) (map[string]int, int) {
	out := map[string]int{}
	n := 0
	for _, s := range all {
		n += s.downstreamNew
		for k, v := range s.framing {
			out[k] += v
		}
	}
	return out, n
}

func startNginx(endpoint string) (string, int, func()) {
	h, port, e := net.SplitHostPort(endpoint)
	check(e)
	up, e := strconv.Atoi(port)
	check(e)
	if h != "127.0.0.1" || up < 1024 || up > 65535 {
		panic("invalid fixture endpoint")
	}
	l := listen()
	local := l.Addr().(*net.TCPAddr).Port
	addr := l.Addr().String()
	check(l.Close())
	if local < 1024 || local == up {
		panic("invalid frontend port")
	}
	raw, e := os.ReadFile(*nginxTemplate)
	check(e)
	if len(raw) > 65536 || fmt.Sprintf("%x", sha256.Sum256(raw)) != *nginxTemplateSHA {
		panic("nginx template lock mismatch")
	}
	idle := 2
	if *clients == 1 {
		idle = 1
	}
	buffering := "off"
	if *server == "nginx-buffered" {
		buffering = "on"
	}
	template := string(raw)
	values := []string{"{{LISTEN}}", strconv.Itoa(local), "{{UPSTREAM}}", strconv.Itoa(up), "{{CLIENTS}}", strconv.Itoa(*clients), "{{IDLE}}", strconv.Itoa(idle), "{{BUFFERING}}", buffering}
	for i := 0; i < len(values); i += 2 {
		if !strings.Contains(template, values[i]) {
			panic("missing config template field")
		}
	}
	config := strings.NewReplacer(values...).Replace(template)
	if strings.Contains(config, "{{") || strings.Contains(config, "}}") {
		panic("unresolved config field")
	}
	cwd, e := os.Getwd()
	check(e)
	real, e := filepath.EvalSymlinks(cwd)
	check(e)
	if real != cwd {
		panic("noncanonical trial prefix")
	}
	for _, name := range []string{"nginx.conf", "nginx.pid", "client-body", "proxy-temp"} {
		if _, e := os.Lstat(name); !os.IsNotExist(e) {
			panic("stale nginx trial path")
		}
	}
	check(os.WriteFile("nginx.conf", []byte(config), 0600))
	check(os.Mkdir("client-body", 0700))
	check(os.Mkdir("proxy-temp", 0700))
	verify := func(name string, args ...string) []byte {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		out, e := exec.CommandContext(ctx, *binary, args...).CombinedOutput()
		check(os.WriteFile(name, out, 0600))
		check(e)
		return out
	}
	version := verify("nginx-version.txt", "-V")
	if !strings.HasPrefix(string(version), "nginx version: nginx/1.30.9\n") {
		panic("unexpected Nginx version")
	}
	verify("config-check.txt", "-t", "-p", cwd+"/", "-c", "nginx.conf")
	cmd := exec.Command(*binary, "-p", cwd+"/", "-c", "nginx.conf")
	cmd.Stdout = os.Stderr
	cmd.Stderr = os.Stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGTERM}
	check(cmd.Start())
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	stop := func() {
		check(cmd.Process.Signal(syscall.SIGQUIT))
		select {
		case e := <-done:
			check(e)
		case <-time.After(5 * time.Second):
			cmd.Process.Kill()
			<-done
			panic("Nginx failed graceful exit")
		}
	}
	probe := &http.Client{Timeout: 250 * time.Millisecond, Transport: &http.Transport{DisableKeepAlives: true}, CheckRedirect: rejectRedirect}
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		select {
		case e := <-done:
			panic(fmt.Sprintf("Nginx exited: %v", e))
		default:
		}
		resp, e := probe.Get("http://" + addr + "/healthz")
		if e == nil {
			body, err := io.ReadAll(io.LimitReader(resp.Body, 1))
			resp.Body.Close()
			if err == nil && resp.StatusCode == 200 && len(body) == 0 && len(ownedChildren(cmd.Process.Pid)) == 4 {
				return addr, cmd.Process.Pid, stop
			}
		}
		time.Sleep(20 * time.Millisecond)
	}
	stop()
	panic("Nginx not ready with four workers")
}

func ownedChildren(pid int) []int {
	raw, e := os.ReadFile(fmt.Sprintf("/proc/%d/task/%d/children", pid, pid))
	check(e)
	children := []int{}
	seen := map[int]bool{}
	for _, x := range strings.Fields(string(raw)) {
		v, e := strconv.Atoi(x)
		check(e)
		if v <= 1 || seen[v] {
			panic("invalid child")
		}
		seen[v] = true
		children = append(children, v)
	}
	sort.Ints(children)
	return children
}
func snapshotBackend(pid int, arm string) []processSample {
	if arm == "direct" {
		return nil
	}
	if pid <= 1 {
		panic("missing backend PID")
	}
	children := ownedChildren(pid)
	if (arm == "pg" && len(children) != 0) || (arm != "pg" && len(children) != 4) {
		panic("unexpected backend process topology")
	}
	out := []processSample{process(pid)}
	for _, c := range children {
		s := process(c)
		if s.ParentPID != pid {
			panic("worker parent mismatch")
		}
		out = append(out, s)
	}
	if fmt.Sprint(children) != fmt.Sprint(ownedChildren(pid)) {
		panic("backend topology changed while sampling")
	}
	return out
}
func identity(a, b processSample) bool {
	return a.PID == b.PID && a.StartTicks == b.StartTicks && a.ParentPID == b.ParentPID && a.Nice == b.Nice && a.CgroupSHA256 == b.CgroupSHA256 && b.UserTicks >= a.UserTicks && b.SystemTicks >= a.SystemTicks
}
func compareBackend(before, after []processSample, d0, d1 processSample, seconds float64) ([]processPair, map[string]any) {
	if !identity(d0, d1) || len(before) != len(after) || seconds <= 0 {
		panic("participant identity/clock changed")
	}
	if len(before) == 0 {
		return nil, nil
	}
	pairs := []processPair{}
	ticks, rss, hwm, pss, fds := 0, 0, 0, 0, 0
	pssOK := true
	rssBefore := 0
	pssBefore := 0
	pssBeforeOK := true
	for i, a := range before {
		b := after[i]
		if !identity(a, b) || a.CgroupSHA256 != d0.CgroupSHA256 {
			panic("backend identity/cgroup changed")
		}
		pairs = append(pairs, processPair{a, b})
		ticks += b.UserTicks - a.UserTicks + b.SystemTicks - a.SystemTicks
		rss += b.RSSKiB
		rssBefore += a.RSSKiB
		hwm += b.PeakRSSKiB
		fds += b.FDs
		if b.PSSKiB == nil {
			pssOK = false
		} else {
			pss += *b.PSSKiB
		}
		if a.PSSKiB == nil {
			pssBeforeOK = false
		} else {
			pssBefore += *a.PSSKiB
		}
	}
	var pssValue, pssBeforeValue any
	if pssOK {
		pssValue = pss
	}
	if pssBeforeOK {
		pssBeforeValue = pssBefore
	}
	return pairs, map[string]any{"cpu_ticks": ticks, "cpu_percent": 100 * float64(ticks) / float64(*hz) / seconds, "rss_sum_before_kib": rssBefore, "rss_sum_after_kib": rss, "pss_sum_before_kib": pssBeforeValue, "pss_sum_after_kib": pssValue, "vmhwm_sum_upper_bound_kib": hwm, "fds_after": fds}
}
func assertBackendExited(all []processSample) {
	for _, s := range all {
		if _, e := os.Stat(fmt.Sprintf("/proc/%d", s.PID)); !os.IsNotExist(e) {
			panic("backend process remains")
		}
	}
}
func assertNoTempFiles() {
	for _, name := range []string{"client-body", "proxy-temp"} {
		items, e := os.ReadDir(name)
		check(e)
		if len(items) != 0 {
			panic("unexpected Nginx response/request temp file")
		}
	}
}
