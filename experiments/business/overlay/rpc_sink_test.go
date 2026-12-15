package main

import (
	"bytes"
	"context"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracegrpc"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/sdk/resource"
	sdk "go.opentelemetry.io/otel/sdk/trace"
	otlp "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	attrs "go.opentelemetry.io/proto/otlp/common/v1"
	res "go.opentelemetry.io/proto/otlp/resource/v1"
	trace "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/emptypb"
)

func tempSink(t *testing.T) *sink {
	t.Helper()
	s, err := newSink(filepath.Join(t.TempDir(), "test.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	return s
}
func data(t *testing.T, s *sink) []byte {
	t.Helper()
	b, err := os.ReadFile(s.path)
	if err != nil {
		t.Fatal(err)
	}
	return b
}
func attr(k, v string) *attrs.KeyValue {
	return &attrs.KeyValue{Key: k, Value: &attrs.AnyValue{Value: &attrs.AnyValue_StringValue{StringValue: v}}}
}
func client(n byte) *trace.Span {
	return &trace.Span{Name: place, Kind: trace.Span_SPAN_KIND_CLIENT, TraceId: bytes.Repeat([]byte{0xab}, 16),
		SpanId: bytes.Repeat([]byte{n}, 8), StartTimeUnixNano: 1712345678123456789, EndTimeUnixNano: 1712345678123456811,
		Attributes: []*attrs.KeyValue{attr("private", "secret")}, Status: &trace.Status{Code: trace.Status_STATUS_CODE_OK, Message: "private"}}
}
func request(spans ...*trace.Span) *otlp.ExportTraceServiceRequest {
	return &otlp.ExportTraceServiceRequest{ResourceSpans: []*trace.ResourceSpans{{
		Resource:   &res.Resource{Attributes: []*attrs.KeyValue{attr("service.name", "frontend"), attr("private", "secret")}},
		ScopeSpans: []*trace.ScopeSpans{{Spans: spans}},
	}}}
}

func TestMinimalProjection(t *testing.T) {
	s := tempSink(t)
	if _, err := newSink(s.path); err == nil {
		t.Fatal("reused existing file")
	}
	other, wrong := client(2), client(3)
	other.Name = "prefix" + place
	wrong.Kind = trace.Span_SPAN_KIND_SERVER
	if _, err := s.Export(context.Background(), request(client(1), client(1), other, wrong)); err != nil {
		t.Fatal(err)
	}
	masked := data(t, s)
	for _, needle := range []string{"private", "secret", "abababababababab", "0101010101010101", "17123456781234"} {
		if bytes.Contains(masked, []byte(needle)) {
			t.Fatal("leaked unprojected input")
		}
	}
	var r row
	if json.Unmarshal(masked, &r) != nil || len(r.Trace) != 64 || len(r.Span) != 64 || r.Trace == r.Span || r.Parent != "" || r.Duration != 22 || r.Status != "ok" || r.start != 0 {
		t.Fatal("wrong projection")
	}
	again := tempSink(t)
	if again.id(client(1).TraceId, nil) == r.Trace {
		t.Fatal("stable across processes")
	}
	req := request(client(4))
	req.ResourceSpans[0].Resource.Attributes = append(req.ResourceSpans[0].Resource.Attributes, attr("service.name", "checkoutservice"))
	if _, err := s.Export(context.Background(), req); err != nil || !bytes.Equal(masked, data(t, s)) {
		t.Fatal("ambiguous service")
	}
}

func TestAtomicValidationAndRetry(t *testing.T) {
	s := tempSink(t)
	for _, bad := range []func(*trace.Span){
		func(p *trace.Span) { p.TraceId = p.TraceId[:15] }, func(p *trace.Span) { p.TraceId = make([]byte, 16) },
		func(p *trace.Span) { p.SpanId = nil }, func(p *trace.Span) { p.ParentSpanId = p.SpanId },
		func(p *trace.Span) { p.ParentSpanId = make([]byte, 8) }, func(p *trace.Span) { p.EndTimeUnixNano = p.StartTimeUnixNano - 1 },
	} {
		span := client(3)
		bad(span)
		if _, err := s.Export(context.Background(), request(client(1), span)); status.Code(err) != codes.InvalidArgument || len(data(t, s)) != 0 {
			t.Fatal("partial batch")
		}
	}
	path := s.path
	s.path = filepath.Join(path, "not-a-directory")
	if _, err := s.Export(context.Background(), request(client(1))); status.Code(err) != codes.Unavailable {
		t.Fatal("unreported write failure")
	}
	s.path = path
	var wg sync.WaitGroup
	for i := 0; i < 10; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := s.Export(context.Background(), request(client(1))); err != nil {
				t.Error("retry failed")
			}
		}()
	}
	wg.Wait()
	if bytes.Count(data(t, s), []byte("\n")) != 1 {
		t.Fatal("lost or duplicated retry")
	}
}

func TestConflictsInvalidateRun(t *testing.T) {
	for _, prior := range []bool{false, true} {
		s := tempSink(t)
		if prior {
			if _, err := s.Export(context.Background(), request(client(1))); err != nil {
				t.Fatal(err)
			}
		}
		b := data(t, s)
		clash := client(1)
		clash.StartTimeUnixNano++
		clash.EndTimeUnixNano++
		if _, err := s.Export(context.Background(), request(client(2), client(1), clash)); status.Code(err) != codes.AlreadyExists {
			t.Fatal("conflict accepted")
		}
		if _, err := s.Export(context.Background(), request(client(3))); status.Code(err) != codes.AlreadyExists {
			t.Fatal("sink not sealed")
		}
		if !bytes.Equal(data(t, s), append(b, []byte("{\"conflict\":true}\n")...)) {
			t.Fatal("partial batch or absent conflict")
		}
	}
}

// The locked SDK and otelgrpc interceptors produce actual OTLP on loopback.
// Only the application handler and gRPC metadata transfer are synthetic.
func TestPinnedSDK(t *testing.T) {
	t.Setenv("OTEL_SERVICE_NAME", "frontend")
	t.Setenv("OTEL_RESOURCE_ATTRIBUTES", "")
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	s := tempSink(t)
	lis, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := grpc.NewServer()
	otlp.RegisterTraceServiceServer(srv, s)
	go srv.Serve(lis)
	defer srv.Stop()
	conn, err := grpc.NewClient("passthrough:///"+lis.Addr().String(), grpc.WithTransportCredentials(insecure.NewCredentials()), grpc.WithNoProxy())
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	provider := func(opts ...sdk.TracerProviderOption) *sdk.TracerProvider {
		exp, err := otlptracegrpc.New(ctx, otlptracegrpc.WithGRPCConn(conn))
		if err != nil {
			t.Fatal(err)
		}
		return sdk.NewTracerProvider(append(opts, sdk.WithSyncer(exp), sdk.WithSampler(sdk.AlwaysSample()))...)
	}
	front := provider() // default resource must honor OTEL_SERVICE_NAME
	defer front.Shutdown(ctx)
	checkout := provider(sdk.WithResource(resource.NewSchemaless(attribute.String("service.name", "checkoutservice"))))
	defer checkout.Shutdown(ctx)
	prop := otelgrpc.WithPropagators(propagation.TraceContext{})
	frontCall := otelgrpc.UnaryClientInterceptor(otelgrpc.WithTracerProvider(front), prop)
	coHandler := otelgrpc.UnaryServerInterceptor(otelgrpc.WithTracerProvider(checkout), prop)
	coCall := otelgrpc.UnaryClientInterceptor(otelgrpc.WithTracerProvider(checkout), prop)
	msg := &emptypb.Empty{}
	err = frontCall(ctx, "/"+place, msg, msg, conn, func(out context.Context, method string, req, resp any, c *grpc.ClientConn, opts ...grpc.CallOption) error {
		md, _ := metadata.FromOutgoingContext(out)
		in := metadata.NewIncomingContext(ctx, md)
		_, err := coHandler(in, req, &grpc.UnaryServerInfo{FullMethod: method}, func(handler context.Context, _ any) (any, error) {
			return msg, coCall(handler, "/"+charge, msg, msg, conn, func(context.Context, string, any, any, *grpc.ClientConn, ...grpc.CallOption) error { return nil })
		})
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]row{}
	for _, line := range bytes.Split(bytes.TrimSpace(data(t, s)), []byte("\n")) {
		var r row
		if json.Unmarshal(line, &r) != nil {
			t.Fatal("invalid SDK output")
		}
		got[r.Service+"/"+r.Kind+"/"+r.Method] = r
	}
	f, c, p := got["frontend/client/PlaceOrder"], got["checkoutservice/server/PlaceOrder"], got["checkoutservice/client/Charge"]
	if len(got) != 3 || f.Trace == "" || f.Trace != c.Trace || c.Trace != p.Trace || c.Parent != f.Span || p.Parent != c.Span {
		t.Fatal("SDK parent chain broken")
	}
}
