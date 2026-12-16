// SDK-level capture on a real in-memory HTTP/2 transport. No exporter.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"strings"
	"sync/atomic"
	"testing"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/propagation"
	sdk "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/stats"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/tap"
	"google.golang.org/grpc/test/bufconn"
)

type methodProbe struct {
	tags, headers, begin, end atomic.Int32
	unexpected                atomic.Bool
}

func (*methodProbe) TagConn(ctx context.Context, _ *stats.ConnTagInfo) context.Context { return ctx }
func (*methodProbe) HandleConn(context.Context, stats.ConnStats)                       {}
func (p *methodProbe) TagRPC(ctx context.Context, info *stats.RPCTagInfo) context.Context {
	if info.FullMethodName != pb.ShippingService_GetQuote_FullMethodName {
		p.unexpected.Store(true)
	}
	p.tags.Add(1)
	return ctx
}
func (p *methodProbe) HandleRPC(_ context.Context, s stats.RPCStats) {
	switch s.(type) {
	case *stats.InHeader:
		p.headers.Add(1)
	case *stats.Begin:
		p.begin.Add(1)
	case *stats.End:
		p.end.Add(1)
	}
}

type quoteSpanRow struct {
	Arm, Registry                                        string
	Tap, Admitted, Entered                               int32
	Tags, Headers, Begin, End                            int32
	HTTP, ClientStart, ClientEnd, ServerStart, ServerEnd int
	ClientStatus, ServerStatus                           int64
	ClientOTel, ServerOTel                               string
	TapLinked, StartLinked, ServerLinked                 bool
	Exported                                             int32
}

func quoteStatus(t *testing.T, span sdk.ReadOnlySpan, kind trace.SpanKind) int64 {
	t.Helper()
	if span.Name() != strings.TrimPrefix(pb.ShippingService_GetQuote_FullMethodName, "/") ||
		span.SpanKind() != kind || !span.SpanContext().IsValid() {
		t.Fatal("unexpected SDK observation")
	}
	var found int
	var code int64
	for _, field := range span.Attributes() {
		if string(field.Key) == "rpc.grpc.status_code" && field.Value.Type() == attribute.INT64 {
			found++
			code = field.Value.AsInt64()
		}
	}
	if found != 1 {
		t.Fatal("missing or ambiguous gRPC status")
	}
	return code
}

type quoteExporter struct{ count atomic.Int32 }

func (e *quoteExporter) ExportSpans(_ context.Context, spans []sdk.ReadOnlySpan) error {
	e.count.Add(int32(len(spans)))
	return nil
}

func (*quoteExporter) Shutdown(context.Context) error { return nil }

// Extra hooks are test-only and never receive a request payload.
type quoteHeaderProbe interface {
	stats.Handler
	register(map[string]grpc.ServiceInfo)
	check(*testing.T, trace.SpanContext)
}

func quoteSpanTrial(t *testing.T, name, arm string, hooks ...quoteHeaderProbe) quoteSpanRow {
	t.Helper()
	row := quoteSpanRow{Arm: arm, ClientStatus: -1, ServerStatus: -1}
	q := &quoteTrace{}
	f := &quoteFixture{name: "route_" + name}
	base := grpc.NewServer()
	pb.RegisterCurrencyServiceServer(base, f)
	pb.RegisterCartServiceServer(base, f)
	pb.RegisterRecommendationServiceServer(base, f)
	defer base.Stop()
	main := q.connect(t, "cart", base)
	defer main.Close()
	front, back := tracetest.NewSpanRecorder(), tracetest.NewSpanRecorder()
	provider := func(s sdk.Sampler, r *tracetest.SpanRecorder) *sdk.TracerProvider {
		return sdk.NewTracerProvider(sdk.WithSampler(s), sdk.WithSpanProcessor(r))
	}
	sampler := sdk.AlwaysSample()
	if arm == "unsampled" {
		sampler = sdk.NeverSample()
	}
	out := &quoteExporter{}
	clientProvider := provider(sdk.AlwaysSample(), front)
	serverProvider := sdk.NewTracerProvider(sdk.WithSampler(sampler), sdk.WithSpanProcessor(back), sdk.WithSyncer(out))
	defer clientProvider.Shutdown(context.Background())
	defer serverProvider.Shutdown(context.Background())
	prop := otelgrpc.WithPropagators(propagation.TraceContext{})
	options := []otelgrpc.Option{otelgrpc.WithTracerProvider(serverProvider), prop}
	if arm == "detached" {
		options[1] = otelgrpc.WithPropagators(propagation.NewCompositeTextMapPropagator())
	}
	unary := otelgrpc.UnaryServerInterceptor(options...)
	probe := &methodProbe{}
	var arrived atomic.Int32
	var propagated atomic.Value
	opts := []grpc.ServerOption{grpc.StatsHandler(probe), grpc.InTapHandle(func(ctx context.Context, info *tap.Info) (context.Context, error) {
		parents := metadata.ValueFromIncomingContext(ctx, "traceparent")
		if info.FullMethodName != pb.ShippingService_GetQuote_FullMethodName || len(parents) != 1 {
			return ctx, status.Error(codes.InvalidArgument, "unexpected quote stream")
		}
		parent := propagation.TraceContext{}.Extract(context.Background(), propagation.MapCarrier{"traceparent": parents[0]})
		propagated.Store(trace.SpanContextFromContext(parent))
		arrived.Add(1)
		return ctx, nil
	})}
	switch arm {
	case "plain":
		opts = append(opts, grpc.UnaryInterceptor(f.intercept))
	case "outer", "unsampled", "detached":
		opts = append(opts, grpc.ChainUnaryInterceptor(unary, f.intercept))
	case "inner":
		opts = append(opts, grpc.ChainUnaryInterceptor(f.intercept, unary))
	case "stats":
		opts = append(opts, grpc.StatsHandler(otelgrpc.NewServerHandler(options...)), grpc.UnaryInterceptor(f.intercept))
	default:
		t.Fatal("unknown recording arm")
	}
	for _, h := range hooks {
		opts = append(opts, grpc.StatsHandler(h))
	}
	service := grpc.NewServer(opts...)
	defer service.Stop()
	switch name {
	case "payment":
		pb.RegisterPaymentServiceServer(service, &pb.UnimplementedPaymentServiceServer{})
	case "recommendation":
		pb.RegisterRecommendationServiceServer(service, &pb.UnimplementedRecommendationServiceServer{})
	case "interceptor", "handler", "ok":
		pb.RegisterShippingServiceServer(service, f)
	default:
		t.Fatal("unknown quote trial")
	}
	registry := service.GetServiceInfo()
	for _, h := range hooks {
		h.register(registry)
	}
	if len(registry) != 1 {
		t.Fatal("unexpected registry")
	}
	for key := range registry {
		row.Registry = key
	}
	listener := bufconn.Listen(1 << 16)
	go service.Serve(listener)
	client, err := grpc.NewClient("passthrough:///shippingservice:50051",
		grpc.WithTransportCredentials(insecure.NewCredentials()), grpc.WithDisableRetry(),
		grpc.WithChainUnaryInterceptor(q.observe, otelgrpc.UnaryClientInterceptor(otelgrpc.WithTracerProvider(clientProvider), prop)),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	if err != nil {
		t.Fatal("cannot configure in-memory client")
	}
	defer client.Close()
	want := []quoteRPC{{"GetSupportedCurrencies", "OK"}, {"GetCart", "OK"}, {"ListRecommendations", "OK"}}
	failure := ""
	if name == "ok" {
		want = append(want, quoteRPC{"GetQuote", "OK"}, quoteRPC{"Convert", "OK"})
	} else {
		want = append(want, quoteRPC{"GetQuote", "Unimplemented"})
		failure = "failed to get shipping quote: rpc error: code = Unimplemented desc = " + routeUnknown
	}
	q.request(t, main, client, failure, want)
	service.GracefulStop()
	if serverProvider.ForceFlush(context.Background()) != nil || serverProvider.Shutdown(context.Background()) != nil {
		t.Fatal("cannot finish local recording")
	}
	row.Exported = out.count.Load()
	if q.row.Warning || probe.unexpected.Load() {
		t.Fatal("unexpected call")
	}
	row.HTTP = q.row.HTTP
	row.Tap, row.Admitted, row.Entered = arrived.Load(), f.admitted.Load(), f.handled.Load()
	row.Tags, row.Headers, row.Begin, row.End = probe.tags.Load(), probe.headers.Load(), probe.begin.Load(), probe.end.Load()
	row.ClientStart, row.ClientEnd = len(front.Started()), len(front.Ended())
	row.ServerStart, row.ServerEnd = len(back.Started()), len(back.Ended())
	if row.ClientStart != 1 || row.ClientEnd != 1 || row.ServerStart > 1 || row.ServerEnd > 1 {
		t.Fatal("unexpected span count")
	}
	caller := front.Ended()[0]
	for _, h := range hooks {
		h.check(t, caller.SpanContext())
	}
	row.ClientStatus = quoteStatus(t, caller, trace.SpanKindClient)
	row.ClientOTel = caller.Status().Code.String()
	link := func(parent trace.SpanContext) bool {
		return parent.IsRemote() && parent.TraceID() == caller.SpanContext().TraceID() &&
			parent.SpanID() == caller.SpanContext().SpanID()
	}
	parent, ok := propagated.Load().(trace.SpanContext)
	row.TapLinked = ok && link(parent)
	if row.ServerStart == 1 {
		started := back.Started()[0]
		row.StartLinked = link(started.Parent()) && started.SpanContext().TraceID() == caller.SpanContext().TraceID()
	}
	if row.ServerEnd == 1 {
		if row.ServerStart != 1 || back.Started()[0].SpanContext().SpanID() != back.Ended()[0].SpanContext().SpanID() {
			t.Fatal("mismatched SDK start and end")
		}
		peer := back.Ended()[0]
		row.ServerStatus = quoteStatus(t, peer, trace.SpanKindServer)
		row.ServerOTel = peer.Status().Code.String()
		row.ServerLinked = link(peer.Parent()) && peer.SpanContext().TraceID() == caller.SpanContext().TraceID()
	}
	return row
}

func TestCartSpan(t *testing.T) {
	rows := []quoteSpanRow{}
	for _, arm := range []string{"plain", "outer", "inner", "stats", "unsampled", "detached"} {
		for _, name := range []string{"payment", "recommendation", "interceptor", "handler", "ok"} {
			rows = append(rows, quoteSpanTrial(t, name, arm))
		}
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode observations")
	}
	fmt.Println("CART_SPAN", string(data))
}
