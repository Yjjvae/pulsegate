// Linux loopback fixture and closed-loop load generator for benchmark_proxy.sh.
// One invocation runs one trial. No dependencies outside the Go standard library.
package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math"
	"net"
	"net/http"
	"net/http/httptrace"
	"os"
	"os/exec"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

var (
	logLevel         = flag.String("log-level", "critical", "gateway access logging: info or critical")
	mode             = flag.String("mode", "reuse", "reuse or slow-reader (independent of server)")
	server           = flag.String("server", "", "direct, pg, nginx-streaming, nginx-buffered")
	nginxTemplate    = flag.String("nginx-template", "", "locked configuration template")
	nginxTemplateSHA = flag.String("nginx-template-sha256", "", "hex SHA256 of locked template")
	size             = flag.Int("bytes", 4096, "response bytes")
	clients          = flag.Int("clients", 100, "concurrent clients")
	workers          = flag.Int("workers", 4, "gateway workers")
	warmup           = flag.Duration("warmup", 5*time.Second, "warmup")
	duration         = flag.Duration("duration", 15*time.Second, "measurement")
	trial            = flag.Int("trial", 1, "trial number")
	binary           = flag.String("gateway", "", "PG or Nginx executable; absent for direct")
	hz               = flag.Int("hz", 100, "getconf CLK_TCK")
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}

// Reject every redirect. A proxy error must never become a fixture GET.
func rejectRedirect(_ *http.Request, _ []*http.Request) error {
	return http.ErrUseLastResponse
}

func listen() net.Listener { l, e := net.Listen("tcp4", "127.0.0.1:0"); check(e); return l }

type firstRequest struct{}

var opens, requests, healthRequests, unexpectedRequests, acceptedConnections atomic.Int64

func upstream(body []byte) string {
	l := listen()
	s := &http.Server{
		ConnContext: func(ctx context.Context, _ net.Conn) context.Context {
			acceptedConnections.Add(1)
			return context.WithValue(ctx, firstRequest{}, new(sync.Once))
		},
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == "GET" && r.URL.Path == "/healthz" && r.URL.RawQuery == "" {
				healthRequests.Add(1)
				w.WriteHeader(200)
				return
			}
			if r.Method != "GET" || r.URL.Path != "/proxy/bench" || r.URL.RawQuery != "" {
				unexpectedRequests.Add(1)
				w.WriteHeader(http.StatusNotFound)
				return
			}
			r.Context().Value(firstRequest{}).(*sync.Once).Do(func() { opens.Add(1) })
			requests.Add(1)
			w.Header().Set("Content-Length", strconv.Itoa(len(body)))
			w.Header().Set("Content-Type", "application/octet-stream")
			w.Write(body)
		}),
	}
	go func() { check(s.Serve(l)) }()
	return l.Addr().String()
}

func gateway(endpoint string) (string, int, func()) {
	l := listen()
	port := l.Addr().(*net.TCPAddr).Port
	addr := l.Addr().String()
	l.Close()
	config := fmt.Sprintf(`server:
  listen_host: 127.0.0.1
  listen_port: %d
  io_threads: %d
routes:
  - path_prefix: /proxy/
    upstream: bench
upstreams:
  - name: bench
    endpoints: ["%s"]
    max_connections_per_endpoint: %d
logging:
  level: %s
  format: json
`, port, *workers, endpoint, *clients, *logLevel)
	path := fmt.Sprintf("%s-%d-%d.yaml", *mode, *size, *trial)
	check(os.WriteFile(path, []byte(config), 0600))
	preflight, err := exec.Command(*binary, "--check-config", path).CombinedOutput()
	check(err)
	if string(preflight) != "Configuration valid: "+path+"\n" {
		panic("unexpected config preflight")
	}
	check(os.WriteFile("config-check.txt", preflight, 0600))
	cmd := exec.Command(*binary, "--config", path)
	cmd.Stderr = os.Stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGTERM}
	check(cmd.Start())
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	stop := func() {
		check(cmd.Process.Signal(syscall.SIGTERM))
		select {
		case err := <-done:
			check(err)
		case <-time.After(5 * time.Second):
			cmd.Process.Kill()
			<-done
			panic("gateway failed to drain")
		}
	}
	probe := &http.Client{Timeout: 250 * time.Millisecond, Transport: &http.Transport{DisableKeepAlives: true}, CheckRedirect: rejectRedirect}
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		select {
		case err := <-done:
			panic(fmt.Sprintf("gateway exited: %v", err))
		default:
		}
		resp, err := probe.Get("http://" + addr + "/readyz")
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == 200 {
				return addr, cmd.Process.Pid, stop
			}
		}
		time.Sleep(20 * time.Millisecond)
	}
	stop()
	panic("gateway not ready")
}

type samples struct {
	codes         map[string]int
	latency, ttfb []int64
	ttfbMissing   int
	framing       map[string]int
	downstreamNew int
}

type sampleAudit struct {
	Latency     int `json:"latency_count"`
	TTFB        int `json:"ttfb_count"`
	MissingTTFB int `json:"missing_ttfb"`
}

func (s *samples) recordComplete(latency, first int64) {
	s.codes["200"]++
	s.latency = append(s.latency, latency)
	if first < 0 {
		s.ttfbMissing++
	} else {
		s.ttfb = append(s.ttfb, first)
	}
}

func audit(s samples) sampleAudit {
	return sampleAudit{Latency: len(s.latency), TTFB: len(s.ttfb), MissingTTFB: s.ttfbMissing}
}

func (s *samples) run(url string, body []byte, until time.Time) {
	tr := &http.Transport{MaxConnsPerHost: 1, MaxIdleConnsPerHost: 1, DisableCompression: true}
	defer tr.CloseIdleConnections()
	client := http.Client{Transport: tr, Timeout: 5 * time.Second, CheckRedirect: rejectRedirect}
	buf := make([]byte, 16*1024)
	if *mode == "slow-reader" {
		buf = buf[:4096]
	}
	for time.Now().Before(until) {
		var first atomic.Int64
		first.Store(-1) // -1 is absent; 0us is a valid observed first-byte time.
		req, err := http.NewRequest("GET", url, nil)
		check(err)
		start := time.Now()
		trace := &httptrace.ClientTrace{GotFirstResponseByte: func() { first.CompareAndSwap(-1, time.Since(start).Microseconds()) }, GotConn: func(info httptrace.GotConnInfo) {
			if !info.Reused {
				s.downstreamNew++
			}
		}}
		resp, err := client.Do(req.WithContext(httptrace.WithClientTrace(req.Context(), trace)))
		if err != nil {
			s.codes["transport"]++
			continue
		}
		if resp.StatusCode != 200 {
			io.Copy(io.Discard, resp.Body)
			resp.Body.Close()
			s.codes[strconv.Itoa(resp.StatusCode)]++
			continue
		}
		pos := 0
		valid := true
		bodyStart := time.Now()
		for {
			n, e := resp.Body.Read(buf)
			if pos+n > len(body) || !bytes.Equal(buf[:n], body[pos:pos+n]) {
				valid = false
			}
			pos += n
			// Limit each slow reader to 512 KiB/s regardless of HTTP segmentation.
			if *mode == "slow-reader" {
				time.Sleep(time.Until(bodyStart.Add(time.Duration(pos) * time.Second / (512 * 1024))))
			}
			if e != nil {
				if e != io.EOF {
					valid = false
				}
				break
			}
		}
		resp.Body.Close()
		if pos != len(body) || !valid {
			s.codes["invalid_body"]++
			continue
		}
		s.recordComplete(time.Since(start).Microseconds(), first.Load())
		s.framing[wireFraming(resp, len(body))]++
	}
}

func load(url string, body []byte, period time.Duration) []samples {
	out := make([]samples, *clients)
	until := time.Now().Add(period)
	var wg sync.WaitGroup
	for i := range out {
		wg.Add(1)
		go func(s *samples) {
			defer wg.Done()
			s.codes = map[string]int{}
			s.framing = map[string]int{}
			s.run(url, body, until)
		}(&out[i])
	}
	wg.Wait()
	return out
}

// Numeric participant diagnostics only; sampled outside the measured load.
// The driver process includes both fixture and clients, not separate CPU scopes.
type processSample struct {
	PID             int      `json:"pid"`
	ParentPID       int      `json:"parent_pid"`
	RSSKiB          int      `json:"rss_kib"`
	PSSKiB          *int     `json:"pss_kib"`
	FDs             int      `json:"fd_count"`
	UserTicks       int      `json:"user_ticks"`
	SystemTicks     int      `json:"system_ticks"`
	StartTicks      int64    `json:"start_ticks"`
	Nice            int      `json:"nice"`
	PeakRSSKiB      int      `json:"peak_rss_kib"`
	CgroupSHA256    string   `json:"cgroup_sha256"`
	Schedstat       []uint64 `json:"schedstat"`
	ReadStartUnixNS int64    `json:"read_start_unix_ns"`
	ReadEndUnixNS   int64    `json:"read_end_unix_ns"`
	ReadElapsedNS   int64    `json:"read_elapsed_ns"`
}

func process(pid int) processSample {
	begin := time.Now()
	stat, e := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	check(e)
	fields := strings.Fields(string(stat)[strings.LastIndex(string(stat), ")")+1:])
	if len(fields) < 20 {
		panic("bad process stat")
	}
	pp, e := strconv.Atoi(fields[1])
	check(e)
	u, e := strconv.Atoi(fields[11])
	check(e)
	k, e := strconv.Atoi(fields[12])
	check(e)
	nice, e := strconv.Atoi(fields[16])
	check(e)
	startTicks, e := strconv.ParseInt(fields[19], 10, 64)
	check(e)
	f, e := os.Open(fmt.Sprintf("/proc/%d/status", pid))
	check(e)
	defer f.Close()
	sample := processSample{PID: pid, ParentPID: pp, UserTicks: u, SystemTicks: k, StartTicks: startTicks, Nice: nice}
	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		if strings.HasPrefix(scanner.Text(), "VmHWM:") {
			h, e := strconv.Atoi(strings.Fields(scanner.Text())[1])
			check(e)
			sample.PeakRSSKiB = h
		}
		if strings.HasPrefix(scanner.Text(), "VmRSS:") {
			h, e := strconv.Atoi(strings.Fields(scanner.Text())[1])
			check(e)
			sample.RSSKiB = h
		}
	}
	check(scanner.Err())
	if sample.PeakRSSKiB <= 0 || sample.RSSKiB <= 0 {
		panic("missing VmHWM/VmRSS")
	}
	fd, e := os.ReadDir(fmt.Sprintf("/proc/%d/fd", pid))
	check(e)
	sample.FDs = len(fd)
	if raw, err := os.ReadFile(fmt.Sprintf("/proc/%d/smaps_rollup", pid)); err == nil {
		for _, line := range strings.Split(string(raw), "\n") {
			if strings.HasPrefix(line, "Pss:") {
				fields := strings.Fields(line)
				if len(fields) != 3 || fields[2] != "kB" {
					panic("invalid Pss")
				}
				v, err := strconv.Atoi(fields[1])
				check(err)
				if v < 0 {
					panic("negative Pss")
				}
				sample.PSSKiB = &v
				break
			}
		}
	}
	cg, e := os.ReadFile(fmt.Sprintf("/proc/%d/cgroup", pid))
	check(e)
	sample.CgroupSHA256 = fmt.Sprintf("%x", sha256.Sum256(cg))
	if raw, err := os.ReadFile(fmt.Sprintf("/proc/%d/schedstat", pid)); err == nil {
		parts := strings.Fields(string(raw))
		if len(parts) == 3 {
			values := make([]uint64, 3)
			valid := true
			for i, v := range parts {
				values[i], err = strconv.ParseUint(v, 10, 64)
				if err != nil {
					valid = false
					break
				}
			}
			if valid {
				sample.Schedstat = values
			}
		}
	}
	finish := time.Now()
	sample.ReadStartUnixNS = begin.UnixNano()
	sample.ReadEndUnixNS = finish.UnixNano()
	sample.ReadElapsedNS = finish.Sub(begin).Nanoseconds()
	return sample
}

type processPair struct {
	Before processSample `json:"before"`
	After  processSample `json:"after"`
}

func pct(v []int64, p float64) any {
	if len(v) == 0 {
		return nil
	}
	return v[int(math.Ceil(p*float64(len(v))))-1]
}

// Scrape once after timing/process sampling; require explicit gauges from the
// frozen candidate, including zero current buffers/waiters when idle.
func frameMetrics(base string) map[string]int {
	client := http.Client{Timeout: 3 * time.Second, CheckRedirect: rejectRedirect}
	resp, err := client.Get(base + "/metrics")
	check(err)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		panic("metrics status")
	}
	const metricsLimit = 4 * 1024 * 1024
	raw, err := io.ReadAll(io.LimitReader(resp.Body, metricsLimit+1))
	check(err)
	if len(raw) > metricsLimit {
		panic("metrics response exceeds evidence limit")
	}
	check(os.WriteFile("metrics-after.prom", raw, 0600))
	metrics := map[string]int{}
	scanner := bufio.NewScanner(bytes.NewReader(raw))
	for scanner.Scan() {
		fields := strings.Fields(scanner.Text())
		if len(fields) != 2 {
			continue
		}
		switch fields[0] {
		case "pulsegate_proxy_body_frame_peak_bytes", "pulsegate_proxy_body_frame_bytes",
			"pulsegate_output_buffer_bytes", "pulsegate_upstream_pool_waiters":
			if _, exists := metrics[fields[0]]; exists {
				panic("duplicate metric")
			}
			value, err := strconv.Atoi(fields[1])
			check(err)
			metrics[fields[0]] = value
		}
	}
	check(scanner.Err())
	if len(metrics) != 4 {
		panic("missing frame/pool metric")
	}
	return metrics
}

func warmupCounts(samples []samples) (map[string]int, sampleAudit) {
	counts := map[string]int{"200": 0, "502": 0, "503": 0, "504": 0, "transport": 0, "invalid_body": 0}
	var countsAudit sampleAudit
	for _, sample := range samples {
		for code, count := range sample.codes {
			counts[code] += count
		}
		countsAudit.Latency += len(sample.latency)
		countsAudit.TTFB += len(sample.ttfb)
		countsAudit.MissingTTFB += sample.ttfbMissing
	}
	return counts, countsAudit
}

func main() {
	flag.Parse()
	_, explicitParallel := os.LookupEnv("GOMAXPROCS")
	if explicitParallel || runtime.NumCPU() != 4 || runtime.GOMAXPROCS(0) != 4 {
		panic("expected Go default 4/4")
	}
	checkExecutionBoundary()
	if *workers != 4 || *warmup != 5*time.Second || *duration != 15*time.Second || *hz < 1 || *trial < 1 || *trial > 78 || *logLevel != "critical" {
		panic("frozen trial parameters")
	}
	if !scheduled(*trial, *server, *mode, *size, *clients) {
		panic("not a locked A3.5 trial")
	}
	if *server == "direct" && *binary != "" {
		panic("direct must not launch backend")
	}
	if *server != "direct" && *binary == "" {
		panic("missing backend")
	}
	body := make([]byte, *size)
	for i := range body {
		body[i] = byte(i % 251)
	}
	addr := upstream(body)
	driverPID := os.Getpid()
	pid := 0
	var stop func()
	if *server == "pg" {
		addr, pid, stop = gateway(addr)
	} else if *server != "direct" {
		addr, pid, stop = startNginx(addr)
	}
	defer func() {
		if stop != nil {
			stop()
		}
	}()
	url := "http://" + addr + "/proxy/bench"
	warm := load(url, body, *warmup)
	warmCounts, warmAudit := warmupCounts(warm)
	warmFrame, warmDown := wireAudit(warm)
	initial, base, initialTCP := opens.Load(), requests.Load(), acceptedConnections.Load()
	backendBefore := snapshotBackend(pid, *server)
	driverBefore := process(driverPID)
	start := time.Now()
	all := load(url, body, *duration)
	finish := time.Now()
	driverAfter := process(driverPID)
	backendAfter := snapshotBackend(pid, *server)
	pairs, resources := compareBackend(backendBefore, backendAfter, driverBefore, driverAfter, finish.Sub(start).Seconds())
	finishOpens, finishRequests, finishTCP := opens.Load(), requests.Load(), acceptedConnections.Load()
	counts, measuredAudit := warmupCounts(all)
	frame, down := wireAudit(all)
	var latency, ttfb []int64
	for _, s := range all {
		latency = append(latency, s.latency...)
		ttfb = append(ttfb, s.ttfb...)
	}
	for _, v := range [][]int64{latency, ttfb} {
		sort.Slice(v, func(i, j int) bool { return v[i] < v[j] })
	}
	var gauges map[string]int
	if *server == "pg" {
		gauges = frameMetrics("http://" + addr)
	}
	if stop != nil {
		halt := stop
		stop = nil
		halt()
		assertBackendExited(backendAfter)
	}
	if *server == "nginx-streaming" || *server == "nginx-buffered" {
		assertNoTempFiles()
	}
	check(json.NewEncoder(os.Stdout).Encode(map[string]any{
		"server": *server, "behavior": *mode, "bytes": *size, "trial": *trial, "clients": *clients, "workers": *workers,
		"seconds": finish.Sub(start).Seconds(), "counts": counts, "success_rps": float64(len(latency)) / finish.Sub(start).Seconds(),
		"p50_us": pct(latency, .50), "p99_us": pct(latency, .99), "ttfb_p50_us": pct(ttfb, .50), "ttfb_p99_us": pct(ttfb, .99),
		"new_connections": finishOpens - initial, "upstream_requests": finishRequests - base, "fixture_tcp_accepts": finishTCP - initialTCP, "downstream_new_connections": down,
		"warmup_counts": warmCounts, "warmup_sample_audit": warmAudit, "sample_audit": measuredAudit,
		"warmup_upstream_requests": base, "warmup_new_connections": initial, "warmup_fixture_tcp_accepts": initialTCP, "warmup_downstream_new_connections": warmDown,
		"all_upstream_requests": requests.Load(), "all_upstream_connections": opens.Load(), "all_fixture_tcp_accepts": acceptedConnections.Load(), "upstream_health_requests": healthRequests.Load(), "unexpected_fixture_requests": unexpectedRequests.Load(),
		"warmup_wire_framing": warmFrame, "wire_framing": frame, "frame_metrics": gauges, "log_level": *logLevel,
		"backend_processes": pairs, "backend_resources": resources, "driver_process": processPair{driverBefore, driverAfter}, "process_hz": *hz,
		"go_runtime":            map[string]any{"num_cpu": runtime.NumCPU(), "gomaxprocs": runtime.GOMAXPROCS(0), "explicit_gomaxprocs": explicitParallel},
		"measure_start_unix_ns": start.UnixNano(), "measure_end_unix_ns": finish.UnixNano(), "owned_backend_exited": true,
	}))
}
