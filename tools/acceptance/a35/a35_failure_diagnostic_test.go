package main

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

// Pure projection only: no listener, request, subprocess, sleep or namespace.
func TestFailureDiagnosticProjection(t *testing.T) {
	phaseStart := time.Now().Add(-time.Second)
	start := phaseStart.Add(time.Millisecond)
	secret := "synthetic-not-for-serialization"
	resp := &http.Response{StatusCode: 502, ContentLength: 16, Header: http.Header{"X-Secret": []string{secret}}}
	d := newFailure("warmup", 1, 1, phaseStart, start, 20, 1, 0, "non_200", nil, resp, 16, nil, false, false)
	if d.Phase != "warmup" || d.ClientOrdinal != 1 || d.RequestOrdinal != 1 || d.StartUS != 1000 || d.CompleteUS < d.StartUS || d.TTFBUS != 20 || d.GotConnNew != 1 || d.GotConnReused != 0 || d.Category != "non_200" || d.StatusCode != 502 || d.DeclaredLength != 16 || d.Framing != "content-length" || d.BodyBytes != 16 || d.BodyEnd != "eof" || d.BodyReadError != "none" {
		t.Fatal("wrong complete non-200 projection", d)
	}
	transport := newFailure("measurement", 2, 4, phaseStart, start, -1, 1, 1, "transport", errors.New(secret), nil, 0, nil, false, false)
	if transport.TransportError != "other" || transport.StatusCode != 0 || transport.Framing != "not_open" || transport.BodyEnd != "not_open" || transport.TTFBUS != -1 || transport.GotConnReused != 1 {
		t.Fatal("wrong transport projection", transport)
	}
	resp.StatusCode, resp.ContentLength, resp.TransferEncoding = 200, -1, []string{"chunked"}
	bad := newFailure("measurement", 2, 5, phaseStart, start, 10, 0, 1, "invalid_body", nil, resp, 4, io.ErrUnexpectedEOF, true, true)
	if bad.Framing != "chunked" || bad.BodyEnd != "read_error" || bad.BodyReadError != "unexpected_eof" || !bad.BodyCloseError || !bad.ByteCheckFailed || diagnosticError(syscall.ECONNRESET) != "connection_reset" {
		t.Fatal("wrong malformed response projection", bad)
	}
	var budget atomic.Uint64
	var retained []failureDiagnostic
	for i := 0; i < diagnosticLimit+1; i++ {
		if reserveDiagnostic(&budget) {
			retained = append(retained, d)
		}
	}
	rows := summarizeFailures([]samples{{codes: map[string]int{"200": 200, "502": diagnosticLimit + 1}, failures: retained}})
	if rows.Total != diagnosticLimit+1 || rows.Omitted != 1 || len(rows.Rows) != diagnosticLimit || len(summarizeFailures(nil).Rows) != 0 {
		t.Fatal("diagnostic count discrepancy", rows)
	}
	b, err := json.Marshal([]failureDiagnostic{d, transport, bad})
	if err != nil || strings.Contains(string(b), secret) {
		t.Fatal("unsafe projection")
	}
}
