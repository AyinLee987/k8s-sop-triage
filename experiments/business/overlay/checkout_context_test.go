// Run only as a test overlay of the hash-checked checkoutservice.
// Each receiver is a synthetic in-memory dependency. No card is supplied.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"path"
	"sync"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/test/bufconn"
)

type orderFixture struct {
	pb.UnimplementedCartServiceServer
	pb.UnimplementedShippingServiceServer
	pb.UnimplementedCurrencyServiceServer
	pb.UnimplementedProductCatalogServiceServer
	pb.UnimplementedPaymentServiceServer
	pb.UnimplementedEmailServiceServer
}

func (*orderFixture) GetCart(_ context.Context, req *pb.GetCartRequest) (*pb.Cart, error) {
	return &pb.Cart{UserId: req.UserId, Items: []*pb.CartItem{{ProductId: "synthetic", Quantity: 1}}}, nil
}

func (*orderFixture) GetProduct(_ context.Context, req *pb.GetProductRequest) (*pb.Product, error) {
	return &pb.Product{Id: req.Id, PriceUsd: &pb.Money{CurrencyCode: "USD", Units: 5}}, nil
}

func (*orderFixture) GetQuote(context.Context, *pb.GetQuoteRequest) (*pb.GetQuoteResponse, error) {
	return &pb.GetQuoteResponse{CostUsd: &pb.Money{CurrencyCode: "USD", Units: 2}}, nil
}

func (*orderFixture) Convert(_ context.Context, req *pb.CurrencyConversionRequest) (*pb.Money, error) {
	return req.From, nil
}

func (*orderFixture) Charge(_ context.Context, req *pb.ChargeRequest) (*pb.ChargeResponse, error) {
	if req.GetCreditCard() != nil || req.Amount.GetCurrencyCode() != "USD" || req.Amount.GetUnits() != 7 || req.Amount.GetNanos() != 0 {
		return nil, fmt.Errorf("unexpected synthetic charge")
	}
	return &pb.ChargeResponse{TransactionId: "fixture"}, nil
}

func (*orderFixture) ShipOrder(context.Context, *pb.ShipOrderRequest) (*pb.ShipOrderResponse, error) {
	return &pb.ShipOrderResponse{TrackingId: "fixture"}, nil
}

func (*orderFixture) EmptyCart(context.Context, *pb.EmptyCartRequest) (*pb.Empty, error) {
	return &pb.Empty{}, nil
}

func (*orderFixture) SendOrderConfirmation(context.Context, *pb.SendOrderConfirmationRequest) (*pb.Empty, error) {
	return &pb.Empty{}, nil
}

func contextCheckout(t *testing.T, observe grpc.UnaryServerInterceptor, client ...grpc.UnaryClientInterceptor) *checkoutService {
	t.Helper()
	saved := log.Out
	log.SetOutput(io.Discard)
	previous, propagator := otel.GetTracerProvider(), otel.GetTextMapPropagator()
	provider := sdktrace.NewTracerProvider(sdktrace.WithSampler(sdktrace.AlwaysSample()))
	otel.SetTracerProvider(provider)
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
	t.Cleanup(func() {
		log.SetOutput(saved)
		otel.SetTextMapPropagator(propagator)
		otel.SetTracerProvider(previous)
		_ = provider.Shutdown(context.Background())
	})
	lis := bufconn.Listen(1 << 20)
	server := grpc.NewServer(grpc.ChainUnaryInterceptor(otelgrpc.UnaryServerInterceptor(), observe))
	f := new(orderFixture)
	pb.RegisterCartServiceServer(server, f)
	pb.RegisterProductCatalogServiceServer(server, f)
	pb.RegisterCurrencyServiceServer(server, f)
	pb.RegisterShippingServiceServer(server, f)
	pb.RegisterPaymentServiceServer(server, f)
	pb.RegisterEmailServiceServer(server, f)
	go func() { _ = server.Serve(lis) }()
	t.Cleanup(func() { server.Stop(); _ = lis.Close() })
	client = append(client, otelgrpc.UnaryClientInterceptor())
	conn, err := grpc.NewClient("passthrough:///fixture",
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return lis.DialContext(ctx) }),
		grpc.WithChainUnaryInterceptor(client...))
	if err != nil {
		t.Fatal("could not initialize fixture client")
	}
	t.Cleanup(func() { _ = conn.Close() })
	return &checkoutService{cartSvcConn: conn, productCatalogSvcConn: conn, currencySvcConn: conn,
		shippingSvcConn: conn, paymentSvcConn: conn, emailSvcConn: conn}
}

func sameOrder() *pb.PlaceOrderRequest {
	return &pb.PlaceOrderRequest{UserId: "synthetic", UserCurrency: "USD", Address: &pb.Address{}}
}

func validOrder(resp *pb.PlaceOrderResponse, err error) bool {
	out := resp.GetOrder()
	return err == nil && out.GetOrderId() != "" && len(out.GetItems()) == 1 &&
		out.GetItems()[0].GetCost().GetUnits() == 5 && out.GetShippingCost().GetUnits() == 2 &&
		out.GetShippingTrackingId() == "fixture"
}

type contextRow struct {
	Method   string `json:"method"`
	Parent   bool   `json:"parent"`
	Deadline bool   `json:"deadline"`
}

func TestOrderContext(t *testing.T) {
	var mu sync.Mutex
	var parent trace.TraceID
	var current []contextRow
	ids := make(map[trace.TraceID]bool)
	observe := func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
		sc := trace.SpanContextFromContext(ctx)
		if !sc.IsValid() {
			return nil, fmt.Errorf("missing receiver span")
		}
		_, bounded := ctx.Deadline()
		mu.Lock()
		current = append(current, contextRow{path.Base(info.FullMethod), sc.TraceID() == parent, bounded})
		ids[sc.TraceID()] = true
		mu.Unlock()
		return handler(ctx, req)
	}
	svc := contextCheckout(t, observe)
	var runs [][]contextRow
	var traces []int
	for i := 0; i < 8; i++ {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		ctx, span := otel.Tracer("lab").Start(ctx, "PlaceOrder")
		mu.Lock()
		parent = span.SpanContext().TraceID()
		current = nil
		clear(ids)
		mu.Unlock()
		result, err := svc.PlaceOrder(ctx, sameOrder())
		span.End()
		cancel()
		if !validOrder(result, err) {
			t.Fatal("unexpected checkout outcome")
		}
		mu.Lock()
		runs = append(runs, current)
		traces = append(traces, len(ids))
		mu.Unlock()
	}
	raw, err := json.Marshal(map[string]any{"orders": runs, "trace_counts": traces})
	if err != nil {
		t.Fatal("invalid aggregate")
	}
	fmt.Println("ORDER_CONTEXT", string(raw))
}
