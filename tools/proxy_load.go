// Linux loopback fixture and closed-loop load generator for benchmark_proxy.sh.
// One invocation runs one trial. No dependencies outside the Go standard library.
package main

import (
	"bufio"
	"bytes"
	"context"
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
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

var (
	logLevel = flag.String("log-level", "critical", "gateway access logging: info or critical")
	mode     = flag.String("mode", "reuse", "direct, close, reuse, slow-upstream, slow-reader")
	size     = flag.Int("bytes", 4096, "response bytes")
	clients  = flag.Int("clients", 100, "concurrent clients")
	workers  = flag.Int("workers", 4, "gateway workers")
	warmup   = flag.Duration("warmup", 5*time.Second, "warmup")
	duration = flag.Duration("duration", 15*time.Second, "measurement")
	trial    = flag.Int("trial", 1, "trial number")
	binary   = flag.String("gateway", "", "gateway executable")
	hz       = flag.Int("hz", 100, "getconf CLK_TCK")
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}
func listen() net.Listener { l, e := net.Listen("tcp4", "127.0.0.1:0"); check(e); return l }

type firstRequest struct{}

var opens, requests atomic.Int64

func upstream(body []byte) string {
	l := listen()
	s := &http.Server{
		ConnContext: func(ctx context.Context, _ net.Conn) context.Context {
			return context.WithValue(ctx, firstRequest{}, new(sync.Once))
		},
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path != "/proxy/bench" {
				w.WriteHeader(200)
				return
			}
			r.Context().Value(firstRequest{}).(*sync.Once).Do(func() { opens.Add(1) })
			requests.Add(1)
			if *mode == "slow-upstream" {
				time.Sleep(20 * time.Millisecond)
			}
			if *mode == "close" {
				w.Header().Set("Connection", "close")
			}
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
	cmd := exec.Command(*binary, "--config", path)
	cmd.Stderr = os.Stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGTERM}
	check(cmd.Start())
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	stop := func() {
		cmd.Process.Signal(syscall.SIGTERM)
		select {
		case err := <-done:
			check(err)
		case <-time.After(5 * time.Second):
			cmd.Process.Kill()
			<-done
			panic("gateway failed to drain")
		}
	}
	probe := &http.Client{Timeout: time.Second, Transport: &http.Transport{DisableKeepAlives: true}}
	for i := 0; i < 100; i++ {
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
}

func (s *samples) run(url string, body []byte, until time.Time) {
	tr := &http.Transport{MaxConnsPerHost: 1, MaxIdleConnsPerHost: 1, DisableCompression: true}
	defer tr.CloseIdleConnections()
	client := http.Client{Transport: tr, Timeout: 5 * time.Second}
	buf := make([]byte, 16*1024)
	if *mode == "slow-reader" {
		buf = buf[:4096]
	}
	for time.Now().Before(until) {
		var first atomic.Int64
		req, err := http.NewRequest("GET", url, nil)
		check(err)
		start := time.Now()
		trace := &httptrace.ClientTrace{GotFirstResponseByte: func() { first.CompareAndSwap(0, time.Since(start).Microseconds()) }}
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
		s.codes["200"]++
		s.latency = append(s.latency, time.Since(start).Microseconds())
		s.ttfb = append(s.ttfb, first.Load())
	}
}

func load(url string, body []byte, period time.Duration) []samples {
	out := make([]samples, *clients)
	until := time.Now().Add(period)
	var wg sync.WaitGroup
	for i := range out {
		wg.Add(1)
		go func(s *samples) { defer wg.Done(); s.codes = map[string]int{}; s.run(url, body, until) }(&out[i])
	}
	wg.Wait()
	return out
}

func process(pid int) (int, int) {
	stat, e := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	check(e)
	fields := strings.Fields(string(stat)[strings.LastIndex(string(stat), ")")+1:])
	u, e := strconv.Atoi(fields[11])
	check(e)
	k, e := strconv.Atoi(fields[12])
	check(e)
	f, e := os.Open(fmt.Sprintf("/proc/%d/status", pid))
	check(e)
	defer f.Close()
	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		if strings.HasPrefix(scanner.Text(), "VmHWM:") {
			h, e := strconv.Atoi(strings.Fields(scanner.Text())[1])
			check(e)
			return u + k, h
		}
	}
	panic("missing VmHWM")
}

func pct(v []int64, p float64) any {
	if len(v) == 0 {
		return nil
	}
	return v[int(math.Ceil(p*float64(len(v))))-1]
}

// Scrape only after timing and process sampling. Older baselines have no
// peak metric, which is distinct from a measured zero.
func bodyFramePeak(base string) any {
	client := http.Client{Timeout: 3 * time.Second}
	resp, err := client.Get(base + "/metrics")
	check(err)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil
	}
	scanner := bufio.NewScanner(resp.Body)
	for scanner.Scan() {
		fields := strings.Fields(scanner.Text())
		if len(fields) == 2 && fields[0] == "pulsegate_proxy_body_frame_peak_bytes" {
			peak, err := strconv.Atoi(fields[1])
			check(err)
			return peak
		}
	}
	check(scanner.Err())
	return nil
}

func main() {
	flag.Parse()
	if *logLevel != "critical" && *logLevel != "info" {
		panic("invalid gateway log level")
	}
	switch *mode {
	case "direct", "close", "reuse", "slow-upstream", "slow-reader":
	default:
		panic("invalid mode")
	}
	if *clients < 1 || *workers < 1 || *duration <= 0 || *warmup < 0 || *size < 1 || *hz < 1 {
		panic("invalid load parameters")
	}
	body := make([]byte, *size)
	for i := range body {
		body[i] = byte(i % 251)
	}
	addr := upstream(body)
	pid := os.Getpid()
	if *mode != "direct" {
		var stop func()
		addr, pid, stop = gateway(addr)
		defer stop()
	}
	url := "http://" + addr + "/proxy/bench"
	load(url, body, *warmup)
	initial, base := opens.Load(), requests.Load()
	ticks, _ := process(pid)
	start := time.Now()
	all := load(url, body, *duration)
	elapsed := time.Since(start).Seconds()
	end, rss := process(pid)
	total := samples{codes: map[string]int{"200": 0, "502": 0, "503": 0, "504": 0, "transport": 0, "invalid_body": 0}}
	for _, s := range all {
		for k, n := range s.codes {
			total.codes[k] += n
		}
		total.latency = append(total.latency, s.latency...)
		total.ttfb = append(total.ttfb, s.ttfb...)
	}
	for _, v := range [][]int64{total.latency, total.ttfb} {
		sort.Slice(v, func(i, j int) bool { return v[i] < v[j] })
	}
	scope := "gateway"
	var peak any
	if *mode == "direct" {
		scope = "load+fixture"
	} else {
		peak = bodyFramePeak("http://" + addr)
	}
	check(json.NewEncoder(os.Stdout).Encode(map[string]any{
		"mode": *mode, "bytes": *size, "trial": *trial, "clients": *clients, "workers": *workers,
		"seconds": elapsed, "counts": total.codes, "success_rps": float64(len(total.latency)) / elapsed,
		"p50_us": pct(total.latency, .50), "p99_us": pct(total.latency, .99), "ttfb_p50_us": pct(total.ttfb, .50), "ttfb_p99_us": pct(total.ttfb, .99),
		"new_connections": opens.Load() - initial, "upstream_requests": requests.Load() - base,
		"peak_body_frame_bytes": peak,
		"log_level":             *logLevel,
		"resource_scope":        scope, "peak_rss_kib": rss, "cpu_percent": 100 * float64(end-ticks) / float64(*hz) / elapsed,
	}))
}
