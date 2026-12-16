// Observe native grpc-go policy retries on one in-process HTTP/2 connection.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"slices"
	"sync"
	"sync/atomic"
	"testing"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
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

const attemptMethod = pb.ShippingService_GetQuote_FullMethodName

// This fixture expects up to three attempts. Absent does not by itself mean first.
func attemptPrevious(md metadata.MD) string {
	v, ok := md["grpc-previous-rpc-attempts"]
	if !ok {
		return "absent"
	}
	if len(v) == 1 && (v[0] == "1" || v[0] == "2") {
		return v[0]
	}
	return "invalid"
}

type attemptKey struct{}
type attemptSlot struct{ started, ended bool }
type attemptStats struct {
	mu                      sync.Mutex
	slots                   []*attemptSlot
	outcomes, headers, taps []string
	conns                   int
	invalid                 bool
}

func (*attemptStats) TagConn(ctx context.Context, _ *stats.ConnTagInfo) context.Context { return ctx }
func (s *attemptStats) HandleConn(_ context.Context, e stats.ConnStats) {
	if _, ok := e.(*stats.ConnBegin); ok {
		s.mu.Lock()
		defer s.mu.Unlock()
		s.conns++
	}
}
func (s *attemptStats) TagRPC(ctx context.Context, info *stats.RPCTagInfo) context.Context {
	s.mu.Lock()
	defer s.mu.Unlock()
	if info.FullMethodName != attemptMethod {
		s.invalid = true
	}
	slot := &attemptSlot{}
	s.slots = append(s.slots, slot)
	return context.WithValue(ctx, attemptKey{}, slot)
}
func (s *attemptStats) HandleRPC(ctx context.Context, e stats.RPCStats) {
	s.mu.Lock()
	defer s.mu.Unlock()
	slot := ctx.Value(attemptKey{}).(*attemptSlot)
	switch msg := e.(type) {
	case *stats.Begin:
		if msg.Client {
			if slot.started || msg.IsTransparentRetryAttempt {
				s.invalid = true
			}
			slot.started = true
		}
	case *stats.End:
		if msg.Client {
			if !slot.started || slot.ended {
				s.invalid = true
			}
			slot.ended = true
			s.outcomes = append(s.outcomes, status.Code(msg.Error).String())
		}
	case *stats.InHeader:
		if !msg.Client {
			if msg.FullMethod != attemptMethod || slot.started {
				s.invalid = true
			}
			slot.started = true
			s.headers = append(s.headers, attemptPrevious(msg.Header))
		}
	}
}
func (s *attemptStats) tap(ctx context.Context, info *tap.Info) (context.Context, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if info.FullMethodName != attemptMethod {
		s.invalid = true
	}
	s.taps = append(s.taps, attemptPrevious(info.Header))
	return ctx, nil
}

type attemptPeer struct {
	*quoteFixture
	fails int32
}

func (p *attemptPeer) GetQuote(ctx context.Context, req *pb.GetQuoteRequest) (*pb.GetQuoteResponse, error) {
	if p.handled.Load() < p.fails {
		p.handled.Add(1)
		if p.name == "committed" {
			if err := grpc.SendHeader(ctx, metadata.Pairs("x-fixture", "committed")); err != nil {
				return nil, err
			}
		}
		return nil, status.Error(codes.Unavailable, "synthetic failure")
	}
	return p.quoteFixture.GetQuote(ctx, req)
}

type attemptRow struct {
	Mode, Case, Registry      string
	HTTP                      int
	Attempts, Previous, Spans []string
	SpanForArrival            []int
	Admitted, Entered         int32
}

func retryTrial(t *testing.T, mode, name string) attemptRow {
	t.Helper()
	q := &quoteTrace{row: quoteResult{Case: name}}
	p := &attemptPeer{quoteFixture: &quoteFixture{name: name}}
	policy := "UNAVAILABLE"
	terminal := codes.OK
	switch name {
	case "ok":
	case "recover_one":
		p.fails = 1
	case "recover_two":
		p.fails = 2
	case "exhaust", "committed", "disabled":
		p.fails = 3
		terminal = codes.Unavailable
	case "payment":
		terminal = codes.Unimplemented
	case "payment_forced":
		terminal = codes.Unimplemented
		policy = "UNIMPLEMENTED"
	default:
		t.Fatal("unknown scenario")
	}
	base := grpc.NewServer()
	pb.RegisterCurrencyServiceServer(base, p)
	pb.RegisterCartServiceServer(base, p)
	pb.RegisterRecommendationServiceServer(base, p)
	defer base.Stop()
	main := q.connect(t, "cart", base)
	defer main.Close()

	sending, receiving := &attemptStats{}, &attemptStats{}
	arrivals := newArrivalProbe(3)
	peer := grpc.NewServer(grpc.InTapHandle(receiving.tap), grpc.StatsHandler(receiving), grpc.StatsHandler(arrivals), grpc.UnaryInterceptor(p.intercept))
	if terminal == codes.Unimplemented {
		pb.RegisterPaymentServiceServer(peer, &pb.UnimplementedPaymentServiceServer{})
	} else {
		pb.RegisterShippingServiceServer(peer, p)
	}
	arrivals.register(peer.GetServiceInfo())
	defer peer.Stop()
	listener := bufconn.Listen(1 << 16)
	go peer.Serve(listener)
	var dials atomic.Int32
	recorder := tracetest.NewSpanRecorder()
	tp := sdk.NewTracerProvider(sdk.WithSpanProcessor(recorder))
	defer tp.Shutdown(context.Background())
	opts := []otelgrpc.Option{otelgrpc.WithTracerProvider(tp), otelgrpc.WithPropagators(propagation.TraceContext{})}
	// Give every retry the same sampled upstream context. Only the quote path is instrumented.
	root := trace.NewSpanContext(trace.SpanContextConfig{TraceID: trace.TraceID{3}, SpanID: trace.SpanID{5}, TraceFlags: trace.FlagsSampled})
	entry := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, co ...grpc.CallOption) error {
		return invoke(trace.ContextWithSpanContext(ctx, root), method, req, reply, cc, co...)
	}
	config := fmt.Sprintf(`{"methodConfig":[{"name":[{"service":%q,"method":"GetQuote"}],"retryPolicy":{"maxAttempts":3,"initialBackoff":"0.001s","maxBackoff":"0.001s","backoffMultiplier":1.0,"retryableStatusCodes":[%q]}}]}`, pb.ShippingService_ServiceDesc.ServiceName, policy)
	dial := []grpc.DialOption{
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { dials.Add(1); return listener.DialContext(ctx) }),
		grpc.WithDefaultServiceConfig(config), grpc.WithStatsHandler(sending),
		grpc.WithChainUnaryInterceptor(q.observe, entry),
	}
	if mode == "unary" {
		dial = append(dial, grpc.WithChainUnaryInterceptor(otelgrpc.UnaryClientInterceptor(opts...)))
	} else {
		dial = append(dial, grpc.WithStatsHandler(otelgrpc.NewClientHandler(opts...)))
	}
	if name == "disabled" {
		dial = append(dial, grpc.WithDisableRetry())
	}
	client, err := grpc.NewClient("passthrough:///shippingservice:50051", dial...)
	if err != nil {
		t.Fatal("invalid retry fixture")
	}
	defer client.Close()
	want := []quoteRPC{{"GetSupportedCurrencies", "OK"}, {"GetCart", "OK"}, {"ListRecommendations", "OK"}, {"GetQuote", terminal.String()}}
	failure := ""
	switch terminal {
	case codes.OK:
		want = append(want, quoteRPC{"Convert", "OK"})
	case codes.Unavailable:
		failure = "failed to get shipping quote: rpc error: code = Unavailable desc = synthetic failure"
	case codes.Unimplemented:
		failure = "failed to get shipping quote: rpc error: code = Unimplemented desc = " + routeUnknown
	}
	q.request(t, main, client, failure, want)
	peer.GracefulStop()

	sending.mu.Lock()
	defer sending.mu.Unlock()
	receiving.mu.Lock()
	defer receiving.mu.Unlock()
	n := len(sending.outcomes)
	if dials.Load() != 1 || sending.conns != 1 || receiving.conns != 1 || sending.invalid || receiving.invalid ||
		n < 1 || n > 3 || len(sending.slots) != n || len(receiving.slots) != n || len(receiving.headers) != n ||
		!slices.Equal(receiving.headers, receiving.taps) || len(arrivals.inbox) != n || int(arrivals.total.Load()) != n ||
		arrivals.missing.Load() != 0 || arrivals.duplicate.Load() != 0 || arrivals.dropped.Load() != 0 || arrivals.unscoped.Load() != 0 {
		t.Fatal("incomplete retry observations")
	}
	row := attemptRow{Mode: mode, Case: name, Registry: arrivals.receiver, HTTP: q.row.HTTP,
		Attempts: sending.outcomes, Previous: receiving.headers, Admitted: p.admitted.Load(), Entered: p.handled.Load()}
	matches := map[arrivalMark]int{}
	if len(recorder.Started()) != len(recorder.Ended()) {
		t.Fatal("unfinished client span")
	}
	for i, span := range recorder.Ended() {
		sc := span.SpanContext()
		key := arrivalMark{sc.TraceID(), sc.SpanID()}
		if sc.TraceID() != root.TraceID() || span.Parent().SpanID() != root.SpanID() || matches[key] != 0 || recorder.Started()[i].SpanContext().SpanID() != sc.SpanID() {
			t.Fatal("unpaired client span")
		}
		matches[key] = i + 1
		row.Spans = append(row.Spans, codes.Code(quoteStatus(t, span, trace.SpanKindClient)).String())
	}
	for i := 0; i < n; i++ {
		idx := matches[<-arrivals.inbox]
		if idx == 0 || !sending.slots[i].ended || !receiving.slots[i].started {
			t.Fatal("missing attempt link")
		}
		row.SpanForArrival = append(row.SpanForArrival, idx)
	}
	return row
}

func TestCartAttempts(t *testing.T) {
	for _, v := range [][]string{{"0"}, {"01"}, {"1", "1"}, {}, {"3"}, {"-1"}} {
		if attemptPrevious(metadata.MD{"grpc-previous-rpc-attempts": v}) != "invalid" {
			t.Fatal("ambiguous previous attempt count")
		}
	}
	rows := []attemptRow{}
	for _, mode := range []string{"unary", "stats"} {
		for _, name := range []string{"ok", "recover_one", "recover_two", "exhaust", "committed", "disabled", "payment", "payment_forced"} {
			rows = append(rows, retryTrial(t, mode, name))
		}
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode attempt observations")
	}
	fmt.Println("CART_ATTEMPTS", string(data))
}
