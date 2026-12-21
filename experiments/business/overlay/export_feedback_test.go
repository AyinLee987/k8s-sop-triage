// Each process initializes one global provider once, just as the original
// application does. An uninstrumented receiver observes batches before filtering.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"strings"
	"sync"
	"testing"
	"time"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	sdk "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	otlp "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	wire "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/health"
	pb "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

const checkMethod = "grpc.health.v1.Health/Check"
const exportMethod = "opentelemetry.proto.collector.trace.v1.TraceService/Export"

type delivery struct {
	method          string
	span, transport trace.SpanContext
}

type rawReceiver struct {
	otlp.UnimplementedTraceServiceServer
	mu         sync.Mutex
	deliveries []delivery
	invalid    bool
}

func (s *rawReceiver) Export(ctx context.Context, req *otlp.ExportTraceServiceRequest) (*otlp.ExportTraceServiceResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	reject := func() (*otlp.ExportTraceServiceResponse, error) {
		s.invalid = true
		return nil, status.Error(codes.InvalidArgument, "unexpected test batch")
	}
	if s.invalid || len(s.deliveries) >= 16 || len(req.ResourceSpans) != 1 || len(req.ResourceSpans[0].ScopeSpans) != 1 {
		return reject()
	}
	group := req.ResourceSpans[0].ScopeSpans[0]
	if len(group.Spans) != 1 {
		return reject()
	}
	sp := group.Spans[0]
	if len(sp.TraceId) != 16 || len(sp.SpanId) != 8 || len(sp.ParentSpanId) != 0 ||
		sp.Kind != wire.Span_SPAN_KIND_CLIENT || sp.GetStatus().GetCode() != wire.Status_STATUS_CODE_UNSET {
		return reject()
	}
	span := trace.NewSpanContext(trace.SpanContextConfig{TraceID: trace.TraceID(sp.TraceId), SpanID: trace.SpanID(sp.SpanId)})
	if !span.IsValid() {
		return reject()
	}
	md, _ := metadata.FromIncomingContext(ctx)
	var transport trace.SpanContext
	if values := md.Get("traceparent"); len(values) > 0 {
		if len(values) != 1 {
			return reject()
		}
		carrier := propagation.MapCarrier{"traceparent": values[0]}
		transport = trace.SpanContextFromContext(propagation.TraceContext{}.Extract(context.Background(), carrier))
		if !transport.IsValid() {
			return reject()
		}
	}
	s.deliveries = append(s.deliveries, delivery{strings.TrimPrefix(sp.Name, "/"), span, transport})
	return &otlp.ExportTraceServiceResponse{}, nil
}

func (s *rawReceiver) count(t *testing.T) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.invalid {
		t.Fatal("invalid OTLP batch")
	}
	return len(s.deliveries)
}

func sameID(a, b trace.SpanContext) bool {
	return a.TraceID() == b.TraceID() && a.SpanID() == b.SpanID()
}

func verifyDelivery(t *testing.T, received []delivery, local []sdk.ReadOnlySpan) (int, int) {
	t.Helper()
	if len(received) == 0 || len(local) < len(received) || len(local) > len(received)+1 {
		t.Fatal("missing local or exported observations")
	}
	seen := map[trace.SpanID]bool{}
	headers, generated := 0, 0
	for i, s := range local {
		id := s.SpanContext()
		if !id.IsValid() || seen[id.SpanID()] || s.SpanKind() != trace.SpanKindClient {
			t.Fatal("invalid or reused span")
		}
		seen[id.SpanID()] = true
		expected := checkMethod
		if i > 0 {
			expected = exportMethod
			generated++
		}
		if strings.TrimPrefix(s.Name(), "/") != expected {
			t.Fatal("unexpected local RPC")
		}
		if i == len(received) {
			continue
		}
		r := received[i]
		if r.method != expected || !sameID(r.span, id) {
			t.Fatal("mismatched OTLP payload")
		}
		if r.transport.IsValid() {
			if i+1 == len(local) {
				continue
			} // the final shutdown call can outlive recording
			if !sameID(r.transport, local[i+1].SpanContext()) {
				t.Fatal("wrong export trace context")
			}
			headers++
		}
	}
	return headers, generated
}

func TestExportFeedback(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	receiver := &rawReceiver{}
	server := grpc.NewServer()
	otlp.RegisterTraceServiceServer(server, receiver)
	pb.RegisterHealthServer(server, health.NewServer())
	go server.Serve(listener)
	defer server.Stop()
	addr := listener.Addr().String()
	t.Setenv("COLLECTOR_SERVICE_ADDR", addr)
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	prop := propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{})
	var business *grpc.ClientConn
	// Application-specific bootstrap is inserted in the isolated test copy.
	// BOOTSTRAP
	defer business.Close()
	tp, ok := otel.GetTracerProvider().(*sdk.TracerProvider)
	if !ok {
		t.Fatal("missing SDK provider")
	}
	rec := tracetest.NewSpanRecorder()
	tp.RegisterSpanProcessor(rec)
	if err := tp.ForceFlush(ctx); err != nil || receiver.count(t) != 0 || len(rec.Ended()) != 0 {
		t.Fatal("nonempty idle export")
	}
	resp, err := pb.NewHealthClient(business).Check(ctx, &pb.HealthCheckRequest{})
	if err != nil || resp.GetStatus() != pb.HealthCheckResponse_SERVING {
		t.Fatal("health check failed")
	}
	var samples []int
	timed := os.Getenv("OTEL_BSP_SCHEDULE_DELAY") == "80"
	if timed {
		time.Sleep(480 * time.Millisecond)
		samples = append(samples, receiver.count(t))
	} else {
		for i := 0; i < 4; i++ {
			if err := tp.ForceFlush(ctx); err != nil {
				t.Fatal("flush failed")
			}
			samples = append(samples, receiver.count(t))
		}
	}
	before := samples[len(samples)-1]
	if err := tp.Shutdown(ctx); err != nil {
		t.Fatal("shutdown failed")
	}
	after := receiver.count(t)
	receiver.mu.Lock()
	defer receiver.mu.Unlock()
	headers, generated := verifyDelivery(t, receiver.deliveries, rec.Ended())
	data, err := json.Marshal(map[string]any{
		"samples": samples, "shutdown_extra": after - before,
		"export_spans_seen": generated, "verified_headers": headers,
		"business_delivered": 1, "export_spans_delivered": after - 1,
	})
	if err != nil {
		t.Fatal("cannot encode counts")
	}
	fmt.Println("EXPORT_FEEDBACK", string(data))
}
