// Probe the RPC at two return boundaries. The trial label is only used to
// construct the in-memory peers and to verify the observation after the call.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"sync/atomic"
	"testing"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"github.com/sirupsen/logrus"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/tap"
	"google.golang.org/grpc/test/bufconn"
)

const returnsKey = "x-quote-return-probe"

type returnPoint struct {
	id, code string
}

type quoteReturns struct {
	*quoteFixture
	recoverServer    bool
	arrivals         atomic.Int32
	request          atomic.Value
	method, dispatch atomic.Pointer[returnPoint]
	invalid          atomic.Bool
}

func receivedID(ctx context.Context) string {
	values := metadata.ValueFromIncomingContext(ctx, returnsKey)
	if len(values) != 1 {
		return ""
	}
	return values[0]
}

func (f *quoteReturns) mark(ctx context.Context, dst *atomic.Pointer[returnPoint], err error) {
	p := &returnPoint{id: receivedID(ctx), code: status.Code(err).String()}
	if p.id == "" || !dst.CompareAndSwap(nil, p) {
		f.invalid.Store(true)
	}
}

func (f *quoteReturns) GetQuote(ctx context.Context, req *pb.GetQuoteRequest) (*pb.GetQuoteResponse, error) {
	result, err := f.quoteFixture.GetQuote(ctx, req)
	f.mark(ctx, &f.method, err)
	return result, err
}

// Match the specific fault before replacing it. The real currency fixture
// validates this amount on the subsequent Convert call of a successful cart.
func recoveredShippingCost(err error) *pb.Money {
	if status.Code(err) != codes.Unimplemented || status.Convert(err).Message() != routeUnknown {
		return nil
	}
	return &pb.Money{CurrencyCode: "USD", Units: 2}
}

func (f *quoteReturns) intercept(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
	result, err := f.quoteFixture.intercept(ctx, req, info, handler)
	if f.name == "route_after" && err == nil {
		result, err = nil, status.Error(codes.Unimplemented, routeUnknown)
	}
	if f.recoverServer {
		cost := recoveredShippingCost(err)
		if cost == nil {
			f.invalid.Store(true)
		} else {
			result, err = &pb.GetQuoteResponse{CostUsd: cost}, nil
		}
	}
	f.mark(ctx, &f.dispatch, err)
	return result, err
}

type returnObservation struct {
	quoteRouteResult
	Method      string `json:"method_return"`
	Dispatch    string `json:"dispatch_return"`
	InnerClient string `json:"inner_client"`
}

func (f *quoteReturns) read(t *testing.T, point *returnPoint, count int32, id string) string {
	t.Helper()
	if point == nil && count == 0 {
		return ""
	}
	if count != 1 || point == nil || point.id != id || id == "" || f.invalid.Load() {
		t.Fatal("unpaired local return")
	}
	return point.code
}

// A local capture must bind the original frontend entries before anonymizing
// them. The request identifier never becomes part of returnObservation.
type quoteReturnHook interface {
	logrus.Hook
	checkArrival(string)
}

func quoteReturnTrial(t *testing.T, name string) returnObservation {
	t.Helper()
	return quoteReturnWithHook(t, name, nil)
}

func quoteReturnWithHook(t *testing.T, name string, hook quoteReturnHook) returnObservation {
	t.Helper()
	q := &quoteTrace{}
	fixed := &quoteFixture{}
	base := grpc.NewServer()
	pb.RegisterCurrencyServiceServer(base, fixed)
	pb.RegisterCartServiceServer(base, fixed)
	pb.RegisterRecommendationServiceServer(base, fixed)
	defer base.Stop()
	ordinary := q.connect(t, "cart", base)
	defer ordinary.Close()

	f := &quoteReturns{quoteFixture: &quoteFixture{name: "route_" + name}}
	// Reuse the original method or post-method fault. Only actual returns
	// call mark, before and after the server interceptor has run.
	switch name {
	case "recover_both", "recover_server", "recover_client":
		f.name = "route_handler"
		f.recoverServer = name != "recover_client"
	case "recover_after":
		f.name = "route_after"
	}
	srv := grpc.NewServer(grpc.UnaryInterceptor(f.intercept), grpc.InTapHandle(func(ctx context.Context, info *tap.Info) (context.Context, error) {
		id := receivedID(ctx)
		if id == "" || info.FullMethodName != pb.ShippingService_GetQuote_FullMethodName {
			f.invalid.Store(true)
			return ctx, status.Error(codes.InvalidArgument, "unexpected local request")
		}
		f.request.Store(id)
		f.arrivals.Add(1)
		return ctx, nil
	}))
	defer srv.Stop()
	switch name {
	case "payment":
		pb.RegisterPaymentServiceServer(srv, &pb.UnimplementedPaymentServiceServer{})
	case "recommendation":
		pb.RegisterRecommendationServiceServer(srv, &pb.UnimplementedRecommendationServiceServer{})
	case "interceptor", "handler", "after", "client", "ok", "recover_both", "recover_server", "recover_client", "recover_after":
		pb.RegisterShippingServiceServer(srv, f)
	default:
		t.Fatal("unrecognized return trial")
	}
	registry := srv.GetServiceInfo()
	if len(registry) != 1 {
		t.Fatal("ambiguous receiver")
	}
	registered := ""
	for service := range registry {
		switch service {
		case pb.ShippingService_ServiceDesc.ServiceName:
			registered = "shippingservice"
		case pb.PaymentService_ServiceDesc.ServiceName:
			registered = "paymentservice"
		case pb.RecommendationService_ServiceDesc.ServiceName:
			registered = "recommendationservice"
		default:
			t.Fatal("unknown receiver")
		}
	}

	listener := bufconn.Listen(1 << 16)
	go srv.Serve(listener)
	inner := ""
	tag := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		if q.id == "" || inner != "" || method != pb.ShippingService_GetQuote_FullMethodName {
			t.Fatal("missing or repeated quote call")
		}
		in, ok := req.(*pb.GetQuoteRequest)
		if !ok || in == nil || in.Address != nil || len(in.Items) != 0 {
			t.Fatal("unexpected cart quote request")
		}
		ctx = metadata.AppendToOutgoingContext(ctx, returnsKey, q.id)
		err := invoke(ctx, method, req, reply, cc, opts...)
		inner = status.Code(err).String()
		switch name {
		case "recover_both":
			out, ok := reply.(*pb.GetQuoteResponse)
			if !ok || out == nil || err != nil || out.CostUsd == nil || out.CostUsd.CurrencyCode != "USD" ||
				out.CostUsd.Units != 2 || out.CostUsd.Nanos != 0 {
				t.Fatal("missing recovered quote at the inner client")
			}
			return status.Error(codes.Unimplemented, routeUnknown)
		case "recover_client", "recover_after":
			out, ok := reply.(*pb.GetQuoteResponse)
			cost := recoveredShippingCost(err)
			if !ok || out == nil || cost == nil {
				t.Fatal("unexpected result before client recovery")
			}
			out.CostUsd = cost
			return nil
		}
		if name == "client" && err == nil {
			return status.Error(codes.Unimplemented, routeUnknown)
		}
		return err
	}
	const address = "shippingservice:50051"
	sending := &attemptStats{}
	peer, err := grpc.NewClient("passthrough:///"+address, grpc.WithStatsHandler(sending),
		grpc.WithTransportCredentials(insecure.NewCredentials()), grpc.WithDisableRetry(),
		grpc.WithChainUnaryInterceptor(q.observe, tag),
		grpc.WithContextDialer(func(ctx context.Context, target string) (net.Conn, error) {
			if target != address {
				return nil, fmt.Errorf("unexpected local target")
			}
			return listener.DialContext(ctx)
		}))
	if err != nil {
		t.Fatal("cannot create quote connection")
	}
	defer peer.Close()
	expected := []quoteRPC{{"GetSupportedCurrencies", "OK"}, {"GetCart", "OK"}, {"ListRecommendations", "OK"}}
	failure := ""
	if name == "ok" || name == "recover_server" || name == "recover_client" || name == "recover_after" {
		expected = append(expected, quoteRPC{"GetQuote", "OK"}, quoteRPC{"Convert", "OK"})
	} else {
		expected = append(expected, quoteRPC{"GetQuote", "Unimplemented"})
		failure = "failed to get shipping quote: rpc error: code = Unimplemented desc = " + routeUnknown
	}
	var hooks []logrus.Hook
	if hook != nil {
		hooks = append(hooks, hook)
	}
	q.request(t, ordinary, peer, failure, expected, hooks...)
	arrival, ok := f.request.Load().(string)
	if !ok || !sending.singleClient(inner) || arrival != q.id || f.arrivals.Load() != 1 || f.invalid.Load() || inner == "" || q.row.Warning {
		t.Fatal("ambiguous quote attempt")
	}
	if hook != nil {
		hook.checkArrival(arrival)
	}
	row := quoteRouteResult{
		Case: name, Registered: registered, Tap: f.arrivals.Load(),
		Intercepted: f.admitted.Load(), Handled: f.handled.Load(),
		HTTP: q.row.HTTP, Warning: q.row.Warning, Error: q.row.Error, RPCs: q.row.RPCs,
	}
	return returnObservation{
		quoteRouteResult: row,
		Method:           f.read(t, f.method.Load(), row.Handled, q.id),
		Dispatch:         f.read(t, f.dispatch.Load(), row.Intercepted, q.id),
		InnerClient:      inner,
	}
}

func TestQuoteReturns(t *testing.T) {
	var rows []returnObservation
	for _, name := range []string{"payment", "recommendation", "interceptor", "handler", "after", "client", "ok"} {
		rows = append(rows, quoteReturnTrial(t, name))
	}
	encoded, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode return observations")
	}
	fmt.Println("QUOTE_RETURNS", string(encoded))
}
