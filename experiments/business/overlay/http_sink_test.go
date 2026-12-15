package main

import (
	"bytes"
	"context"
	"encoding/json"
	"path/filepath"
	"testing"

	attrs "go.opentelemetry.io/proto/otlp/common/v1"
	trace "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func httpSpan(id byte, method, path string, code int64) *trace.Span {
	sp := client(id)
	sp.Name = "frontend"
	sp.Kind = trace.Span_SPAN_KIND_SERVER
	sp.ParentSpanId = bytes.Repeat([]byte{7}, 8)
	sp.Attributes = []*attrs.KeyValue{
		attr("http.method", method), attr("http.target", path),
		{Key: "http.status_code", Value: &attrs.AnyValue{Value: &attrs.AnyValue_IntValue{IntValue: code}}},
		attr("other", "private"),
	}
	sp.Status.Code = trace.Status_STATUS_CODE_UNSET
	if code == 500 {
		sp.Status.Code = trace.Status_STATUS_CODE_ERROR
	}
	return sp
}

func TestHTTPProjection(t *testing.T) {
	ctx := context.Background()
	s := tempSink(t)
	s.httpMode = true
	post := httpSpan(1, "POST", "/cart", 302)
	get := httpSpan(2, "GET", "/cart", 500)
	get.StartTimeUnixNano += 100
	get.EndTimeUnixNano += 100
	product := httpSpan(3, "GET", "/product/0PUK6V6EV0", 200)
	product.Status = nil // an omitted OTLP status defaults to UNSET
	order := httpSpan(4, "POST", "/cart/checkout", 200)
	warmup := httpSpan(5, "GET", "/cart", 200)
	warmup.ParentSpanId = nil
	other := request(httpSpan(6, "POST", "/cart", 500))
	other.ResourceSpans[0].Resource.Attributes[0] = attr("service.name", "checkoutservice")
	// Export order is arbitrary. Preserve both siblings, collapse retries.
	for _, spans := range [][]*trace.Span{
		{get, get, warmup, client(9)},
		{post, get, product, order},
	} {
		if _, err := s.Export(ctx, request(spans...)); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := s.Export(ctx, other); err != nil {
		t.Fatal(err)
	}
	raw := data(t, s)
	for _, text := range []string{"private", "secret", "0PUK6V6EV0", "abababababababab", "0101010101010101", "0707070707070707"} {
		if bytes.Contains(raw, []byte(text)) {
			t.Fatal("unprojected attribute or identifier in HTTP snapshot")
		}
	}
	var got []row
	for _, line := range bytes.Split(bytes.TrimSpace(raw), []byte("\n")) {
		var r row
		var fields map[string]json.RawMessage
		if json.Unmarshal(line, &r) != nil || json.Unmarshal(line, &fields) != nil || len(fields) != 11 ||
			r.Kind != "server" || r.Service != "frontend" || r.Duration != 22 ||
			r.Trace != "57817bd3e3cb9f8e60e866f30b610a519cf08a016a276f37a1eb72b1d09ba3f0" ||
			r.Parent != "40ed79fbb2843876ac101835f5c0ae443aa01ac5ddc9fa76c424ea205e0e33eb" {
			t.Fatal("unexpected HTTP shape or client correlation")
		}
		got = append(got, r)
	}
	if len(got) != 4 || got[0].Method != "GET" || got[0].Route != "/cart" || got[0].Code != 500 ||
		got[0].Status != "error" || got[0].StartNS != get.StartTimeUnixNano ||
		got[0].Span != "ec542dbe4561ccd111b811de4df857b7c88d48dd8cff93d7c3b328dd8225299c" ||
		got[1].Method != "POST" || got[1].Code != 302 || got[1].Status != "unset" ||
		got[1].Span != "fe0680f57c4f2ecf26a0314b50386d53e8daf56dddd502e97bd0013f91adf8f2" ||
		got[2].Route != "/product" || got[2].Code != 200 || got[3].Route != "/cart/checkout" {
		t.Fatal("lost or incorrect HTTP hop")
	}
	ordinary := tempSink(t)
	if _, err := ordinary.Export(ctx, request(post, get, client(9))); err != nil {
		t.Fatal(err)
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal(data(t, ordinary), &fields) != nil || len(fields) != 8 || string(fields["method"]) != `"PlaceOrder"` {
		t.Fatal("HTTP projection changed the default RPC schema")
	}
}

func TestHTTPMalformedSealsWholeBatch(t *testing.T) {
	ctx := context.Background()
	for name, mutate := range map[string]func(*trace.Span){
		"trace":             func(sp *trace.Span) { sp.TraceId = make([]byte, 16) },
		"span":              func(sp *trace.Span) { sp.SpanId = nil },
		"short parent":      func(sp *trace.Span) { sp.ParentSpanId = []byte{7} },
		"zero parent":       func(sp *trace.Span) { sp.ParentSpanId = make([]byte, 8) },
		"self parent":       func(sp *trace.Span) { sp.ParentSpanId = sp.SpanId },
		"zero start":        func(sp *trace.Span) { sp.StartTimeUnixNano = 0 },
		"negative duration": func(sp *trace.Span) { sp.EndTimeUnixNano = sp.StartTimeUnixNano - 1 },
		"operation":         func(sp *trace.Span) { sp.Name = "other" },
		"dropped":           func(sp *trace.Span) { sp.DroppedAttributesCount = 1 },
		"missing method":    func(sp *trace.Span) { sp.Attributes = sp.Attributes[1:] },
		"missing path":      func(sp *trace.Span) { sp.Attributes[1] = attr("other", "/cart") },
		"missing status":    func(sp *trace.Span) { sp.Attributes = sp.Attributes[:2] },
		"string status":     func(sp *trace.Span) { sp.Attributes[2] = attr("http.status_code", "200") },
		"wrong HTTP code":   func(sp *trace.Span) { sp.Attributes[2] = httpSpan(3, "GET", "/cart", 600).Attributes[2] },
		"wrong OTLP status": func(sp *trace.Span) { sp.Status.Code = trace.Status_STATUS_CODE_ERROR },
		"method":            func(sp *trace.Span) { sp.Attributes[0] = attr("http.method", "HEAD") },
		"unrelated":         func(sp *trace.Span) { sp.Attributes[1] = attr("http.target", "/cart/checkout") },
		"query":             func(sp *trace.Span) { sp.Attributes[1] = attr("http.target", "/cart?private") },
		"product":           func(sp *trace.Span) { sp.Attributes[1] = attr("http.target", "/product/other") },
		"duplicate":         func(sp *trace.Span) { sp.Attributes = append(sp.Attributes, sp.Attributes[2]) },
		"conflicting":       func(sp *trace.Span) { sp.Attributes = append(sp.Attributes, attr("http.method", "POST")) },
		"new schema":        func(sp *trace.Span) { sp.Attributes = append(sp.Attributes, attr("url.path", "/cart")) },
	} {
		t.Run(name, func(t *testing.T) {
			s := tempSink(t)
			s.httpMode = true
			bad := httpSpan(2, "GET", "/cart", 200)
			mutate(bad)
			valid := httpSpan(1, "POST", "/cart", 302)
			if _, err := s.Export(ctx, request(valid, bad)); status.Code(err) != codes.InvalidArgument {
				t.Fatal("malformed HTTP span accepted")
			}
			if _, err := s.Export(ctx, request(valid)); status.Code(err) != codes.AlreadyExists ||
				string(data(t, s)) != "{\"conflict\":true}\n" {
				t.Fatal("partial batch or failed to seal")
			}
		})
	}
}

func TestHTTPProjectionConflicts(t *testing.T) {
	ctx := context.Background()
	for _, clash := range []*trace.Span{
		httpSpan(1, "POST", "/cart/checkout", 500),
		httpSpan(1, "GET", "/cart", 500),
		httpSpan(1, "POST", "/cart", 302),
	} {
		s := tempSink(t)
		s.httpMode = true
		if _, err := s.Export(ctx, request(httpSpan(1, "POST", "/cart", 500))); err != nil {
			t.Fatal(err)
		}
		before := data(t, s)
		if _, err := s.Export(ctx, request(clash)); status.Code(err) != codes.AlreadyExists ||
			!bytes.Equal(data(t, s), append(before, []byte("{\"conflict\":true}\n")...)) {
			t.Fatal("conflicting HTTP hop treated as a retry")
		}
	}
}

func TestHTTPConflictWriteRetry(t *testing.T) {
	ctx := context.Background()
	s := tempSink(t)
	s.httpMode = true
	bad := request(httpSpan(1, "GET", "/cart", 200))
	resource := bad.ResourceSpans[0].Resource
	resource.Attributes = append(resource.Attributes, attr("service.name", "checkoutservice"))
	path := s.path
	s.path = filepath.Join(path, "not-a-directory")
	if _, err := s.Export(ctx, bad); status.Code(err) != codes.Unavailable {
		t.Fatal("ambiguous service or failed marker write ignored")
	}
	s.path = path
	for i := 0; i < 2; i++ {
		if _, err := s.Export(ctx, request(httpSpan(2, "GET", "/cart", 200))); status.Code(err) != codes.AlreadyExists ||
			string(data(t, s)) != "{\"conflict\":true}\n" {
			t.Fatal("marker retry lost, duplicated, or accepted a later batch")
		}
	}
}
