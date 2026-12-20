// Observe native grpc-go policy retries on one in-process HTTP/2 connection.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"slices"
	"strings"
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
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
)

type attemptPeer struct {
	*quoteFixture
	fails int32
}

func (p *attemptPeer) GetQuote(ctx context.Context, req *pb.GetQuoteRequest) (*pb.GetQuoteResponse, error) {
	if p.handled.Load() < p.fails {
		p.handled.Add(1)
		if p.name == "committed" || p.name == "both" {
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

type attemptSignals struct {
	Responses          []string
	PolicyMax          int
	RetriesUnavailable bool
	DisableOption      bool
}

func retryTrial(t *testing.T, mode, name string, evidence *attemptSignals, once bool) attemptRow {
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
	case "open", "exhaust", "committed", "disabled", "both":
		p.fails = 3
		terminal = codes.Unavailable
		if once {
			p.fails = 1
			if name == "open" {
				terminal = codes.OK
			}
		}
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

	sending, receiving := &attemptStats{observeResponse: evidence != nil}, &attemptStats{}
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
	if name == "disabled" || name == "both" {
		dial = append(dial, grpc.WithDisableRetry())
		// Observe the actual option at this application's only dial site.
		// grpc.ClientConn.GetMethodConfig alone cannot report this.
		if evidence != nil {
			evidence.DisableOption = true
		}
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
	single := sending.singleClient(terminal.String())

	sending.mu.Lock()
	defer sending.mu.Unlock()
	receiving.mu.Lock()
	defer receiving.mu.Unlock()
	n := len(sending.outcomes)
	if dials.Load() != 1 || sending.conns != 1 || receiving.conns != 1 || sending.invalid || receiving.invalid ||
		single != (n == 1) || n < 1 || n > 3 || len(sending.slots) != n || len(receiving.slots) != n || len(receiving.headers) != n ||
		!slices.Equal(receiving.headers, receiving.taps) || len(arrivals.inbox) != n || int(arrivals.total.Load()) != n ||
		arrivals.missing.Load() != 0 || arrivals.duplicate.Load() != 0 || arrivals.dropped.Load() != 0 || arrivals.unscoped.Load() != 0 {
		t.Fatal("incomplete retry observations")
	}
	if evidence != nil {
		policy := client.GetMethodConfig(attemptMethod).RetryPolicy
		if policy == nil {
			t.Fatal("missing method retry policy")
		}
		evidence.PolicyMax = policy.MaxAttempts
		evidence.RetriesUnavailable = policy.RetryableStatusCodes[codes.Unavailable]
		for _, slot := range sending.slots {
			if slot.response != "HT" && slot.response != "T" {
				t.Fatal("incomplete client response observations")
			}
			evidence.Responses = append(evidence.Responses, slot.response)
		}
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
			rows = append(rows, retryTrial(t, mode, name, nil, false))
		}
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode attempt observations")
	}
	fmt.Println("CART_ATTEMPTS", string(data))
}

func TestCartAttemptSignals(t *testing.T) {
	type sample struct {
		Observed attemptRow
		Signals  attemptSignals
	}
	rows := []sample{}
	for _, mode := range []string{"unary", "stats"} {
		for _, name := range []string{"ok", "recover_one", "recover_two", "exhaust", "committed", "disabled", "payment", "payment_forced", "both"} {
			var next sample
			next.Observed = retryTrial(t, mode, name, &next.Signals, false)
			rows = append(rows, next)
		}
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode response observations")
	}
	fmt.Println("CART_ATTEMPT_SIGNALS", string(data))
}

// One fresh /cart request. The selection stays private to the fixture runner.
func TestCartRetryProbe(t *testing.T) {
	selection, ok := os.LookupEnv("CART_LAB_PROBE")
	if !ok {
		t.Skip("run via cart_retry_probe")
	}
	duration, name, found := strings.Cut(selection, ".")
	if !found || (duration != "once" && duration != "three") ||
		!slices.Contains([]string{"open", "committed", "disabled", "both"}, name) {
		t.Fatal("invalid probe")
	}
	var sample struct {
		Observed attemptRow
		Signals  attemptSignals
	}
	sample.Observed = retryTrial(t, "unary", name, &sample.Signals, duration == "once")
	data, err := json.Marshal(sample)
	if err != nil {
		t.Fatal("cannot encode probe")
	}
	fmt.Println("CART_RETRY_PROBE", string(data))
}
