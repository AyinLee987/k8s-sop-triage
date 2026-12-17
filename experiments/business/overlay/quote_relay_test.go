// Send the same frontend request through two in-memory gRPC hops. The relay
// returns the backend result unchanged unless its own interceptor rewrites it.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"slices"
	"testing"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/tap"
	"google.golang.org/grpc/test/bufconn"
)

type quoteRelay struct {
	*quoteReturns
	backend pb.ShippingServiceClient
}

func (r *quoteRelay) GetQuote(ctx context.Context, req *pb.GetQuoteRequest) (*pb.GetQuoteResponse, error) {
	r.handled.Add(1)
	out := metadata.AppendToOutgoingContext(ctx, returnsKey, receivedID(ctx))
	result, err := r.backend.GetQuote(out, req)
	// This method is a pure forwarder. Its return is also the exact result
	// received by the relay client, before the relay interceptor runs.
	r.mark(ctx, &r.method, err)
	return result, err
}

type relayObservation struct {
	returnObservation
	RelayInner  string `json:"relay_inner"`
	RelayReturn string `json:"relay_return"`
	RelayTap    int32  `json:"relay_tap"`
}

func relayConnection(t *testing.T, address string, srv *grpc.Server, chain ...grpc.UnaryClientInterceptor) *grpc.ClientConn {
	t.Helper()
	listener := bufconn.Listen(1 << 16)
	go srv.Serve(listener)
	t.Cleanup(srv.Stop)
	conn, err := grpc.NewClient("passthrough:///"+address,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithDisableRetry(), grpc.WithChainUnaryInterceptor(chain...),
		grpc.WithContextDialer(func(ctx context.Context, target string) (net.Conn, error) {
			if target != address {
				return nil, fmt.Errorf("unexpected local relay target")
			}
			return listener.DialContext(ctx)
		}))
	if err != nil {
		t.Fatal("cannot create local relay connection")
	}
	t.Cleanup(func() { conn.Close() })
	return conn
}

func relayServer(t *testing.T, probe *quoteReturns, service pb.ShippingServiceServer) *grpc.Server {
	t.Helper()
	srv := grpc.NewServer(grpc.UnaryInterceptor(probe.intercept),
		grpc.InTapHandle(func(ctx context.Context, info *tap.Info) (context.Context, error) {
			id := receivedID(ctx)
			if id == "" || info.FullMethodName != pb.ShippingService_GetQuote_FullMethodName || probe.arrivals.Add(1) != 1 {
				probe.invalid.Store(true)
				return ctx, status.Error(codes.InvalidArgument, "unexpected relay request")
			}
			probe.request.Store(id)
			return ctx, nil
		}))
	pb.RegisterShippingServiceServer(srv, service)
	registry := srv.GetServiceInfo()
	if _, ok := registry[pb.ShippingService_ServiceDesc.ServiceName]; !ok || len(registry) != 1 {
		t.Fatal("unexpected relay service registry")
	}
	return srv
}

func quoteRelayTrial(t *testing.T, name string) relayObservation {
	t.Helper()
	q := &quoteTrace{row: quoteResult{Case: name}}
	base, fixed := grpc.NewServer(), &quoteFixture{}
	pb.RegisterCurrencyServiceServer(base, fixed)
	pb.RegisterCartServiceServer(base, fixed)
	pb.RegisterRecommendationServiceServer(base, fixed)
	ordinary := relayConnection(t, "cart", base, q.observe)

	backend := &quoteReturns{quoteFixture: &quoteFixture{}}
	relay := &quoteRelay{quoteReturns: &quoteReturns{quoteFixture: &quoteFixture{}}}
	switch name {
	case "handler", "after":
		backend.name = "route_" + name
	case "relay":
		relay.name = "route_after"
	case "client", "ok":
	default:
		t.Fatal("unknown relay control")
	}
	backConn := relayConnection(t, "backend:50051", relayServer(t, backend, backend))
	relay.backend = pb.NewShippingServiceClient(backConn)
	inner := ""
	tag := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		if q.id == "" || inner != "" || method != pb.ShippingService_GetQuote_FullMethodName {
			t.Fatal("missing or repeated frontend quote call")
		}
		ctx = metadata.AppendToOutgoingContext(ctx, returnsKey, q.id)
		err := invoke(ctx, method, req, reply, cc, opts...)
		inner = status.Code(err).String()
		if name == "client" && err == nil {
			return status.Error(codes.Unimplemented, routeUnknown)
		}
		return err
	}
	front := relayConnection(t, "shippingservice:50051", relayServer(t, relay.quoteReturns, relay), q.observe, tag)

	expected := []quoteRPC{{"GetSupportedCurrencies", "OK"}, {"GetCart", "OK"}, {"ListRecommendations", "OK"}}
	failure := ""
	if name == "ok" {
		expected = append(expected, quoteRPC{"GetQuote", "OK"}, quoteRPC{"Convert", "OK"})
	} else {
		expected = append(expected, quoteRPC{"GetQuote", "Unimplemented"})
		failure = "failed to get shipping quote: rpc error: code = Unimplemented desc = " + routeUnknown
	}
	q.request(t, ordinary, front, failure, expected)
	if inner == "" || q.row.Warning {
		t.Fatal("missing client return or unexpected recommendation warning")
	}
	for _, hop := range []*quoteReturns{relay.quoteReturns, backend} {
		if hop.invalid.Load() || hop.request.Load() != q.id || hop.arrivals.Load() != 1 ||
			hop.admitted.Load() != 1 || hop.handled.Load() != 1 {
			t.Fatal("unpaired relay hop")
		}
	}
	row := quoteRouteResult{
		Case: name, Registered: "shippingservice", Tap: backend.arrivals.Load(),
		Intercepted: backend.admitted.Load(), Handled: backend.handled.Load(),
		HTTP: q.row.HTTP, Warning: q.row.Warning, Error: q.row.Error, RPCs: q.row.RPCs,
	}
	return relayObservation{
		returnObservation: returnObservation{
			quoteRouteResult: row,
			Method:           backend.read(t, backend.method.Load(), row.Handled, q.id),
			Dispatch:         backend.read(t, backend.dispatch.Load(), row.Intercepted, q.id),
			InnerClient:      inner,
		},
		RelayInner:  relay.read(t, relay.method.Load(), relay.handled.Load(), q.id),
		RelayReturn: relay.read(t, relay.dispatch.Load(), relay.admitted.Load(), q.id),
		RelayTap:    relay.arrivals.Load(),
	}
}

func TestQuoteRelay(t *testing.T) {
	const un = "Unimplemented"
	var rows []relayObservation
	for _, trial := range []struct {
		name string
		want [5]string
	}{
		{"handler", [5]string{un, un, un, un, un}},
		{"after", [5]string{"OK", un, un, un, un}},
		{"relay", [5]string{"OK", "OK", "OK", un, un}},
		{"client", [5]string{"OK", "OK", "OK", "OK", "OK"}},
		{"ok", [5]string{"OK", "OK", "OK", "OK", "OK"}},
	} {
		row := quoteRelayTrial(t, trial.name)
		got := [5]string{row.Method, row.Dispatch, row.RelayInner, row.RelayReturn, row.InnerClient}
		if got != trial.want {
			t.Fatal("unexpected relay return sequence")
		}
		if len(rows) > 0 && trial.name != "ok" {
			first := rows[0]
			if row.HTTP != first.HTTP || row.Warning != first.Warning ||
				row.Error != first.Error || !slices.Equal(row.RPCs, first.RPCs) {
				t.Fatal("different frontend evidence across relay failures")
			}
		}
		rows = append(rows, row)
	}
	encoded, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode relay observations")
	}
	fmt.Println("QUOTE_RELAY", string(encoded))
}
