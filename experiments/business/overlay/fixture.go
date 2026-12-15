// Local-only dependencies. The amount suite observes synthetic prices and
// totals only. Card details are never logged or sent to an external service.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net"
	"os"
	"sync"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
)

type fixtures struct {
	pb.UnimplementedCartServiceServer
	pb.UnimplementedShippingServiceServer
	pb.UnimplementedCurrencyServiceServer
	pb.UnimplementedProductCatalogServiceServer
	pb.UnimplementedRecommendationServiceServer
	pb.UnimplementedPaymentServiceServer
	pb.UnimplementedEmailServiceServer

	cart     pb.CartServiceClient
	mu       sync.Mutex
	events   *json.Encoder
	amounts  bool
	sessions map[string]int
}

func (f *fixtures) record(method, user string, count int, err error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	ev := map[string]any{"method": method, "status": status.Code(err).String()}
	if user != "" {
		if _, ok := f.sessions[user]; !ok {
			f.sessions[user] = len(f.sessions) + 1
		}
		ev["session"] = f.sessions[user]
	}
	if count >= 0 {
		ev["lines"] = count
	}
	if err := f.events.Encode(ev); err != nil {
		log.Fatal(err)
	}
}

func (f *fixtures) GetCart(ctx context.Context, req *pb.GetCartRequest) (*pb.Cart, error) {
	res, err := f.cart.GetCart(ctx, req)
	f.record("cartservice.GetCart", req.UserId, len(res.GetItems()), err)
	return res, err
}

func (f *fixtures) AddItem(ctx context.Context, req *pb.AddItemRequest) (*pb.Empty, error) {
	res, err := f.cart.AddItem(ctx, req)
	f.record("cartservice.AddItem", req.UserId, -1, err)
	return res, err
}

func (f *fixtures) EmptyCart(ctx context.Context, req *pb.EmptyCartRequest) (*pb.Empty, error) {
	res, err := f.cart.EmptyCart(ctx, req)
	f.record("cartservice.EmptyCart", req.UserId, -1, err)
	return res, err
}

func (f *fixtures) GetProduct(ctx context.Context, req *pb.GetProductRequest) (*pb.Product, error) {
	price := &pb.Money{CurrencyCode: "USD", Units: 5, Nanos: 170000000}
	if f.amounts {
		switch req.Id {
		case "66VCHS5JN2":
			price.Units, price.Nanos = 2, 0
		case "1YMWWN1N4O":
			price.Units, price.Nanos = 7, 290000000
		}
		f.observeAmount("catalog", price)
	}
	return &pb.Product{Id: req.Id, Name: "Lab item", PriceUsd: price}, nil
}
func (f *fixtures) GetSupportedCurrencies(context.Context, *pb.Empty) (*pb.GetSupportedCurrenciesResponse, error) {
	return &pb.GetSupportedCurrenciesResponse{CurrencyCodes: []string{"USD"}}, nil
}
func (f *fixtures) Convert(ctx context.Context, req *pb.CurrencyConversionRequest) (*pb.Money, error) {
	return req.From, nil
}
func (f *fixtures) GetQuote(ctx context.Context, req *pb.GetQuoteRequest) (*pb.GetQuoteResponse, error) {
	price := &pb.Money{CurrencyCode: "USD", Units: 2}
	if f.amounts && len(req.Items) == 1 {
		if req.Items[0].ProductId == "1YMWWN1N4O" {
			price.Units, price.Nanos = 3, 500000000
		}
		f.observeAmount("shipping", price)
	}
	return &pb.GetQuoteResponse{CostUsd: price}, nil
}
func (f *fixtures) ShipOrder(context.Context, *pb.ShipOrderRequest) (*pb.ShipOrderResponse, error) {
	return &pb.ShipOrderResponse{TrackingId: "demo-shipment"}, nil
}
func (f *fixtures) observeAmount(kind string, price *pb.Money) {
	f.mu.Lock()
	defer f.mu.Unlock()
	item := map[string]any{"kind": kind, "currency": price.GetCurrencyCode(), "units": price.GetUnits(), "nanos": price.GetNanos()}
	if err := f.events.Encode(item); err != nil {
		log.Fatal(err)
	}
}
func (f *fixtures) Charge(ctx context.Context, req *pb.ChargeRequest) (*pb.ChargeResponse, error) {
	if f.amounts {
		f.observeAmount("charge", req.Amount)
	}
	f.record("paymentservice.Charge", "", -1, nil)
	return &pb.ChargeResponse{TransactionId: "demo-charge"}, nil
}
func (f *fixtures) SendOrderConfirmation(ctx context.Context, req *pb.SendOrderConfirmationRequest) (*pb.Empty, error) {
	if f.amounts {
		// Only allowlisted monetary fields, no addresses or order identifiers.
		for _, line := range req.GetOrder().GetItems() {
			f.observeAmount("order_unit", line.GetCost())
			f.mu.Lock()
			if err := f.events.Encode(map[string]any{"kind": "order_quantity", "quantity": line.GetItem().GetQuantity()}); err != nil {
				log.Fatal(err)
			}
			f.mu.Unlock()
		}
		f.observeAmount("order_shipping", req.GetOrder().GetShippingCost())
	}
	f.record("emailservice.SendOrderConfirmation", "", -1, nil)
	return &pb.Empty{}, nil
}
func (f *fixtures) ListRecommendations(context.Context, *pb.ListRecommendationsRequest) (*pb.ListRecommendationsResponse, error) {
	return &pb.ListRecommendationsResponse{}, nil
}

func main() {
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		log.Fatal(err)
	}
	events, err := os.OpenFile(os.Args[1], os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		log.Fatal(err)
	}
	defer events.Close()
	conn, err := grpc.NewClient("127.0.0.1:"+os.Args[2], grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		log.Fatal(err)
	}
	defer conn.Close()
	f := &fixtures{amounts: os.Getenv("BOUTIQUE_AMOUNT_LAB") == "1", cart: pb.NewCartServiceClient(conn), sessions: map[string]int{}, events: json.NewEncoder(events)}
	srv := grpc.NewServer()
	pb.RegisterCartServiceServer(srv, f)
	pb.RegisterCurrencyServiceServer(srv, f)
	pb.RegisterProductCatalogServiceServer(srv, f)
	pb.RegisterShippingServiceServer(srv, f)
	pb.RegisterRecommendationServiceServer(srv, f)
	pb.RegisterPaymentServiceServer(srv, f)
	pb.RegisterEmailServiceServer(srv, f)
	fmt.Println("ready", lis.Addr())
	log.Fatal(srv.Serve(lis))
}
