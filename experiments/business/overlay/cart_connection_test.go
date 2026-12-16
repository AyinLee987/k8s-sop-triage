// Keep one HTTP handler and the same logical target while changing only the
// listener chosen at dial time. No DNS, TCP, Kubernetes or external service.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"sync/atomic"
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

const linkKey = "x-local-quote-request"

type connectionPeer struct {
	listener *bufconn.Listener
	registry string
	fixture  *quoteFixture
	dialed   atomic.Int32
	arrivals atomic.Int32
	last     atomic.Value
}

func newConnectionPeer(t *testing.T, source string) *connectionPeer {
	t.Helper()
	p := &connectionPeer{listener: bufconn.Listen(1 << 16), fixture: &quoteFixture{name: "route_" + source}}
	srv := grpc.NewServer(grpc.UnaryInterceptor(p.fixture.intercept),
		grpc.InTapHandle(func(ctx context.Context, info *tap.Info) (context.Context, error) {
			ids := metadata.ValueFromIncomingContext(ctx, linkKey)
			if info.FullMethodName != pb.ShippingService_GetQuote_FullMethodName || len(ids) != 1 || ids[0] == "" {
				return ctx, status.Error(codes.InvalidArgument, "missing synthetic call link")
			}
			p.last.Store(ids[0])
			p.arrivals.Add(1)
			return ctx, nil
		}))
	switch source {
	case "payment":
		pb.RegisterPaymentServiceServer(srv, &pb.UnimplementedPaymentServiceServer{})
	case "recommendation":
		pb.RegisterRecommendationServiceServer(srv, &pb.UnimplementedRecommendationServiceServer{})
	case "shipping", "interceptor", "handler":
		pb.RegisterShippingServiceServer(srv, p.fixture)
	default:
		t.Fatal("unsupported local peer")
	}
	registry := srv.GetServiceInfo()
	if len(registry) != 1 {
		t.Fatal("unexpected service registry")
	}
	for service := range registry {
		switch service {
		case pb.ShippingService_ServiceDesc.ServiceName:
			p.registry = "shippingservice"
		case pb.PaymentService_ServiceDesc.ServiceName:
			p.registry = "paymentservice"
		case pb.RecommendationService_ServiceDesc.ServiceName:
			p.registry = "recommendationservice"
		default:
			t.Fatal("unrecognized peer")
		}
	}
	go srv.Serve(p.listener)
	t.Cleanup(srv.Stop)
	return p
}

func (p *connectionPeer) counts() [4]int32 {
	return [4]int32{p.dialed.Load(), p.arrivals.Load(), p.fixture.admitted.Load(), p.fixture.handled.Load()}
}

func (p *connectionPeer) delta(before [4]int32) [4]int32 {
	after := p.counts()
	for i := range after {
		after[i] -= before[i]
	}
	return after
}

func connectionClient(t *testing.T, q *quoteTrace, choice *atomic.Pointer[connectionPeer]) *grpc.ClientConn {
	t.Helper()
	const addr = "shippingservice:50051"
	conn, err := grpc.NewClient("passthrough:///"+addr, grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithDisableRetry(),
		grpc.WithUnaryInterceptor(func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
			ctx = metadata.AppendToOutgoingContext(ctx, linkKey, q.id)
			return q.observe(ctx, method, req, reply, cc, invoke, opts...)
		}),
		grpc.WithContextDialer(func(ctx context.Context, target string) (net.Conn, error) {
			if target != addr {
				return nil, fmt.Errorf("unexpected local destination")
			}
			p := choice.Load()
			p.dialed.Add(1)
			return p.listener.DialContext(ctx)
		}))
	if err != nil {
		t.Fatal("cannot configure in-memory connection")
	}
	t.Cleanup(func() { conn.Close() })
	return conn
}

type switchObservation struct {
	Client     string     `json:"client"`
	Configured int        `json:"configured"`
	Receiver   int        `json:"receiver"`
	Registered string     `json:"registered"`
	Dials      int32      `json:"dials"`
	Streams    int32      `json:"streams"`
	Admitted   int32      `json:"admitted"`
	Entered    int32      `json:"entered"`
	HTTP       int        `json:"http"`
	Error      string     `json:"error"`
	RPCs       []quoteRPC `json:"rpcs"`
}

func connectionSequence(t *testing.T, initial, next string) []switchObservation {
	t.Helper()
	q := &quoteTrace{}
	fixed := &quoteFixture{}
	base := grpc.NewServer()
	pb.RegisterCurrencyServiceServer(base, fixed)
	pb.RegisterCartServiceServer(base, fixed)
	pb.RegisterRecommendationServiceServer(base, fixed)
	defer base.Stop()
	main := q.connect(t, "cart", base)
	defer main.Close()
	peers := []*connectionPeer{newConnectionPeer(t, initial)}
	if next != initial {
		peers = append(peers, newConnectionPeer(t, next))
	}
	var choice atomic.Pointer[connectionPeer]
	choice.Store(peers[0])
	warm := connectionClient(t, q, &choice)
	seen := make(map[string]bool)
	rows := []switchObservation{}
	for i, client := range []string{"warm", "old", "new", "old"} {
		if i == 1 {
			choice.Store(peers[len(peers)-1])
		}
		configured := 0
		before := make([][4]int32, len(peers))
		for k, p := range peers {
			if p == choice.Load() {
				configured = k
			}
			before[k] = p.counts()
		}
		*q = quoteTrace{}
		c := warm
		source := initial
		if client == "new" {
			c = connectionClient(t, q, &choice)
			source = next
		}
		expected := []quoteRPC{{"GetSupportedCurrencies", "OK"}, {"GetCart", "OK"}, {"ListRecommendations", "OK"}}
		failure := ""
		if source == "shipping" {
			expected = append(expected, quoteRPC{"GetQuote", "OK"}, quoteRPC{"Convert", "OK"})
		} else {
			expected = append(expected, quoteRPC{"GetQuote", "Unimplemented"})
			failure = "failed to get shipping quote: rpc error: code = Unimplemented desc = " + routeUnknown
		}
		q.request(t, main, c, failure, expected)
		if seen[q.id] || q.row.Warning {
			t.Fatal("unexpected duplicate or warning")
		}
		seen[q.id] = true
		received := -1
		for k, p := range peers {
			diff := p.delta(before[k])
			if diff == [4]int32{} {
				continue
			}
			if received != -1 || diff[1] != 1 || p.last.Load() != q.id {
				t.Fatal("unmatched stream or activity at multiple peers")
			}
			received = k
			rows = append(rows, switchObservation{
				Client: client, Configured: configured, Receiver: k, Registered: p.registry,
				Dials: diff[0], Streams: diff[1], Admitted: diff[2], Entered: diff[3],
				HTTP: q.row.HTTP, Error: q.row.Error, RPCs: q.row.RPCs,
			})
		}
		if received < 0 {
			t.Fatal("no matching quote stream")
		}
	}
	return rows
}

func TestCartConnectionRoute(t *testing.T) {
	panel := [][]switchObservation{}
	for _, pair := range [][2]string{
		{"shipping", "shipping"}, {"payment", "payment"}, {"payment", "shipping"}, {"shipping", "payment"},
		{"recommendation", "shipping"}, {"interceptor", "shipping"}, {"handler", "shipping"},
	} {
		panel = append(panel, connectionSequence(t, pair[0], pair[1]))
	}
	data, err := json.Marshal(panel)
	if err != nil {
		t.Fatal("cannot encode observations")
	}
	fmt.Println("CART_CONNECTION", string(data))
}
