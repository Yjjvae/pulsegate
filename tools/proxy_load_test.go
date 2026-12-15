package main

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

// Never classify a fast failure or a truncated, otherwise correct prefix as success.
func TestBodyValidation(t *testing.T) {
	for _, tc := range []struct {
		name, body, length string
		code               int
		want               string
	}{
		{"valid", "abcd", "4", 200, "200"},
		{"short", "abc", "4", 200, "invalid_body"},
		{"extra", "abcde", "5", 200, "invalid_body"},
		{"corrupt", "abxc", "4", 200, "invalid_body"},
		{"rejected", "abcd", "4", 503, "503"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				w.Header().Set("Content-Length", tc.length)
				w.WriteHeader(tc.code)
				w.Write([]byte(tc.body))
			}))
			defer server.Close()
			s := samples{codes: map[string]int{}}
			s.run(server.URL, []byte("abcd"), time.Now().Add(30*time.Millisecond))
			if s.codes[tc.want] == 0 || len(s.codes) != 1 || len(s.latency) != s.codes["200"] || len(s.ttfb) != s.codes["200"] {
				t.Fatalf("unexpected counts %v with %d samples", s.codes, len(s.latency))
			}
		})
	}
}

func TestBodyFramePeak(t *testing.T) {
	for _, tc := range []struct {
		text string
		want any
	}{
		{"# TYPE pulsegate_proxy_body_frame_peak_bytes gauge\npulsegate_proxy_body_frame_peak_bytes 8200\n", 8200},
		{"pulsegate_proxy_body_frame_peak_bytes 0\n", 0},
		{"pulsegate_output_buffer_bytes 12\n", nil},
	} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
			if req.URL.Path != "/metrics" {
				t.Errorf("unexpected path: %s", req.URL.Path)
			}
			w.Write([]byte(tc.text))
		}))
		got := bodyFramePeak(server.URL)
		server.Close()
		if got != tc.want {
			t.Errorf("got %v, want %v", got, tc.want)
		}
	}
}
