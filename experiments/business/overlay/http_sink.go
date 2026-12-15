// Opt-in projection for the loopback journey only. The client preselects fresh
// random IDs for each operation. The runner discards this file with the sandbox.
package main

import (
	"crypto/sha256"
	"encoding/hex"
	"math"

	trace "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func journeyID(traceID, spanID []byte) string {
	h := sha256.New()
	h.Write([]byte("journey-v1"))
	h.Write(traceID)
	h.Write(spanID)
	return hex.EncodeToString(h.Sum(nil))
}

// Only the pinned otelhttp schema is accepted. The shared projection validates
// span IDs, parent, interval and status before any row can reach the snapshot.
func httpRow(name string, sp *trace.Span) (row, error) {
	if sp.GetKind() != trace.Span_SPAN_KIND_SERVER || len(sp.GetParentSpanId()) == 0 ||
		(name != "" && name != "frontend") {
		return row{}, nil
	}
	invalid := status.Error(codes.InvalidArgument, "invalid journey HTTP span")
	if name == "" || sp.GetName() != "frontend" || sp.GetDroppedAttributesCount() != 0 ||
		sp.GetEndTimeUnixNano() > math.MaxInt64 {
		return row{}, invalid
	}
	r := row{Service: name, Kind: "server", StartNS: sp.StartTimeUnixNano}
	for _, a := range sp.GetAttributes() {
		switch a.GetKey() {
		case "http.method":
			method := a.GetValue().GetStringValue()
			if r.Method != "" || (method != "GET" && method != "POST") {
				return row{}, invalid
			}
			r.Method = method
		case "http.target":
			if r.Route != "" {
				return row{}, invalid
			}
			switch path := a.GetValue().GetStringValue(); path {
			case "/cart", "/cart/checkout":
				r.Route = path
			case "/product/0PUK6V6EV0":
				r.Route = "/product"
			default:
				return row{}, invalid
			}
		case "http.status_code":
			code := a.GetValue().GetIntValue()
			if r.Code != 0 || (code != 200 && code != 302 && code != 500) {
				return row{}, invalid
			}
			r.Code = int(code)
		case "http.request.method", "url.path", "http.route", "http.response.status_code":
			return row{}, invalid
		}
	}
	if r.Method == "" || r.Route == "" || r.Code == 0 ||
		(r.Route == "/product" && r.Method != "GET") ||
		(r.Route == "/cart/checkout" && r.Method != "POST") {
		return row{}, invalid
	}
	expected := trace.Status_STATUS_CODE_UNSET
	if r.Code == 500 {
		expected = trace.Status_STATUS_CODE_ERROR
	}
	if sp.GetStatus().GetCode() != expected {
		return row{}, invalid
	}
	return r, nil
}
