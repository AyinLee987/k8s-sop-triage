// Loopback-only OTLP receiver for the disposable checkout sandbox.
// Copy alongside http_sink.go in checkoutservice/rpcsink, outside the upstream main package.
package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	otlp "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	trace "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const (
	place   = "hipstershop.CheckoutService/PlaceOrder"
	charge  = "hipstershop.PaymentService/Charge"
	maxRows = 4096 // small, one-shot sandbox; no eviction that could hide conflicting retries
)

type row struct {
	Service  string `json:"service"`
	Kind     string `json:"kind"`
	Method   string `json:"method"`
	Trace    string `json:"trace_id"`
	Span     string `json:"span_id"`
	Parent   string `json:"parent_span_id"`
	Duration uint64 `json:"duration_ns"`
	Status   string `json:"status"`
	Route    string `json:"route,omitempty"`
	Code     int    `json:"code,omitempty"`
	StartNS  uint64 `json:"start_ns,omitempty"`
	start    uint64 // in-memory duplicate check only
}

type sink struct {
	otlp.UnimplementedTraceServiceServer
	mu       sync.Mutex
	key      [32]byte
	path     string
	image    []byte
	seen     map[string]row
	conflict bool
	httpMode bool
}

func newSink(path string) (*sink, error) {
	s := &sink{path: path, seen: make(map[string]row)}
	if _, err := rand.Read(s.key[:]); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return nil, err
	}
	return s, f.Close()
}

// RPC keys are local to one process. A synthetic journey supplies its own random IDs.
func (s *sink) id(traceID, spanID []byte) string {
	if s.httpMode {
		return journeyID(traceID, spanID)
	}
	mac := hmac.New(sha256.New, s.key[:])
	mac.Write(traceID)
	mac.Write(spanID)
	return hex.EncodeToString(mac.Sum(nil))
}

func service(resource *trace.ResourceSpans) string {
	name := ""
	found := false
	for _, a := range resource.GetResource().GetAttributes() {
		if a.GetKey() == "service.name" {
			if found {
				return ""
			}
			found = true
			name = a.GetValue().GetStringValue()
		}
	}
	return name
}

func valid(b []byte, n int) bool { return len(b) == n && !bytes.Equal(b, make([]byte, n)) }

func (s *sink) project(name string, span *trace.Span) (row, error) {
	method := strings.TrimPrefix(span.GetName(), "/")
	r := row{Service: name}
	switch {
	case s.httpMode:
		var err error
		r, err = httpRow(name, span)
		if err != nil || r.Kind == "" {
			return r, err
		}
	case name == "frontend" && method == place && span.Kind == trace.Span_SPAN_KIND_CLIENT:
		r.Kind, r.Method = "client", "PlaceOrder"
	case name == "checkoutservice" && method == place && span.Kind == trace.Span_SPAN_KIND_SERVER:
		r.Kind, r.Method = "server", "PlaceOrder"
	case name == "checkoutservice" && method == charge && span.Kind == trace.Span_SPAN_KIND_CLIENT:
		r.Kind, r.Method = "client", "Charge"
	default:
		return row{}, nil
	}
	if !valid(span.TraceId, 16) || !valid(span.SpanId, 8) ||
		len(span.ParentSpanId) > 0 && (!valid(span.ParentSpanId, 8) || bytes.Equal(span.SpanId, span.ParentSpanId)) ||
		span.StartTimeUnixNano == 0 || span.EndTimeUnixNano < span.StartTimeUnixNano ||
		span.EndTimeUnixNano-span.StartTimeUnixNano > uint64(time.Hour) {
		return row{}, status.Error(codes.InvalidArgument, "invalid target span")
	}
	r.Trace = s.id(span.TraceId, nil)
	r.Span = s.id(span.TraceId, span.SpanId)
	if len(span.ParentSpanId) > 0 {
		r.Parent = s.id(span.TraceId, span.ParentSpanId)
	}
	r.start = span.StartTimeUnixNano
	r.Duration = span.EndTimeUnixNano - r.start
	switch span.GetStatus().GetCode() {
	case trace.Status_STATUS_CODE_UNSET:
		r.Status = "unset"
	case trace.Status_STATUS_CODE_OK:
		r.Status = "ok"
	case trace.Status_STATUS_CODE_ERROR:
		r.Status = "error"
	default:
		return row{}, status.Error(codes.InvalidArgument, "invalid target status")
	}
	return r, nil
}

// Publish one complete snapshot. A concurrent reader must not see half an Export.
func (s *sink) publish(batch []byte) error {
	if len(batch) == 0 {
		return nil
	}
	data := append(s.image, batch...)
	tmp, err := os.CreateTemp(filepath.Dir(s.path), ".rpcsink-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err = tmp.Write(data); err == nil {
		err = tmp.Sync()
	}
	if closeErr := tmp.Close(); err == nil {
		err = closeErr
	}
	if err == nil {
		// A concurrent Windows reader can briefly hold the old snapshot open.
		for attempt := 0; ; attempt++ {
			err = os.Rename(tmp.Name(), s.path)
			if !os.IsPermission(err) || attempt >= 5 {
				break
			}
			time.Sleep(8 * time.Millisecond)
		}
	}
	if err == nil {
		s.image = data
	}
	return err
}

func (s *sink) Export(_ context.Context, req *otlp.ExportTraceServiceRequest) (*otlp.ExportTraceServiceResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	conflict := status.Error(codes.AlreadyExists, "conflicting span")
	ioError := status.Error(codes.Unavailable, "cannot persist batch")
	marker := []byte("{\"conflict\":true}\n")
	invalidate := func(cause error) error {
		if !bytes.HasSuffix(s.image, marker) && s.publish(marker) != nil {
			// If the HTTP snapshot is temporarily locked, refuse further
			// batches and retry the marker on the next Export.
			if s.httpMode {
				s.conflict = true
			}
			return ioError
		}
		s.conflict = true
		return cause
	}
	if s.conflict {
		return nil, invalidate(conflict)
	}
	pending := make(map[string]row)
	var batch bytes.Buffer
	encoder := json.NewEncoder(&batch)
	for _, rs := range req.GetResourceSpans() {
		name := service(rs)
		for _, scope := range rs.GetScopeSpans() {
			for _, sp := range scope.GetSpans() {
				r, err := s.project(name, sp)
				if err != nil {
					if s.httpMode {
						return nil, invalidate(err)
					}
					return nil, err
				}
				if r.Span == "" {
					continue
				}
				prev, ok := s.seen[r.Span]
				if !ok {
					prev, ok = pending[r.Span]
				}
				if ok {
					if prev == r {
						continue
					}
					return nil, invalidate(conflict)
				}
				if len(pending)+len(s.seen) >= maxRows {
					err := status.Error(codes.ResourceExhausted, "sandbox full")
					if s.httpMode {
						return nil, invalidate(err)
					}
					return nil, err
				}
				pending[r.Span] = r
				if err := encoder.Encode(r); err != nil {
					return nil, ioError
				}
			}
		}
	}
	if s.publish(batch.Bytes()) != nil {
		return nil, ioError
	}
	for key, r := range pending {
		s.seen[key] = r
	}
	return &otlp.ExportTraceServiceResponse{}, nil
}

func main() {
	httpMode := len(os.Args) == 3 && os.Args[2] == "--http"
	if len(os.Args) != 2 && !httpMode {
		os.Exit(2)
	}
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		os.Exit(1)
	}
	s, err := newSink(os.Args[1])
	if err != nil {
		os.Exit(1)
	}
	s.httpMode = httpMode
	server := grpc.NewServer(grpc.MaxRecvMsgSize(4 << 20))
	otlp.RegisterTraceServiceServer(server, s)
	fmt.Println("ready", listener.Addr())
	if server.Serve(listener) != nil {
		os.Exit(1)
	}
}
