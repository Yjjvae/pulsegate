package main

import (
	"encoding/json"
	"net/http"
	"os"
	"testing"
)

// Pure tests only; do not create a listener, namespace, process or goroutine.
func TestScheduleCrossCheck(t *testing.T) {
	raw, err := os.ReadFile("schedule.json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []struct {
		Sequence         int
		Server, Behavior string
		Bytes, Clients   int
	}
	if e := json.Unmarshal(raw, &rows); e != nil {
		t.Fatal(e)
	}
	if len(rows) != 78 {
		t.Fatal(len(rows))
	}
	for i, r := range rows {
		if r.Sequence != i+1 || !scheduled(r.Sequence, r.Server, r.Behavior, r.Bytes, r.Clients) {
			t.Fatalf("locked sequence mismatch: %+v", r)
		}
		if scheduled(r.Sequence, r.Server, r.Behavior, r.Bytes+1, r.Clients) {
			t.Fatal("wrong size admitted")
		}
	}
	if scheduled(0, "direct", "reuse", 4096, 1) || scheduled(79, "direct", "reuse", 4096, 1) || scheduled(1, "nginx-buffered", "reuse", 4096, 1) {
		t.Fatal("unexpected schedule admitted")
	}
}
func TestWireFraming(t *testing.T) {
	cases := []struct {
		resp http.Response
		want string
	}{{http.Response{ContentLength: 4096}, "content-length"}, {http.Response{ContentLength: -1, TransferEncoding: []string{"chunked"}}, "chunked"}, {http.Response{ContentLength: -1, Close: true}, "close-delimited"}, {http.Response{ContentLength: 0}, "other"}}
	for _, c := range cases {
		if x := wireFraming(&c.resp, 4096); x != c.want {
			t.Fatal(x, c.want)
		}
	}
}
func TestProcessIdentity(t *testing.T) {
	a := processSample{PID: 4, ParentPID: 2, StartTicks: 10, Nice: 0, CgroupSHA256: "dummy", UserTicks: 1, SystemTicks: 2}
	b := a
	b.UserTicks++
	if !identity(a, b) {
		t.Fatal("stable PID rejected")
	}
	b.StartTicks++
	if identity(a, b) {
		t.Fatal("reused PID accepted")
	}
	b = a
	b.SystemTicks--
	if identity(a, b) {
		t.Fatal("counter went backwards")
	}
}

// Pure policy test: a failed proxy redirect stays a 3xx, not a second GET.
func TestNoRedirect(t *testing.T) {
	if rejectRedirect(&http.Request{}, []*http.Request{{}}) != http.ErrUseLastResponse {
		t.Fatal("redirect policy must keep the original response")
	}
}
