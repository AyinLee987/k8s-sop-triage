// Only registered on the disposable sandbox's loopback fixture.
package main

import (
	"context"
	"encoding/json"
	"log"
	"os"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

// The simulated side effect is an append to a separate, fresh receipt file.
// No request, payment details or stable user identifiers are written.
var receipts *os.File

func openReceipts() {
	var err error
	receipts, err = os.OpenFile("receipts.jsonl", os.O_CREATE|os.O_EXCL|os.O_WRONLY|os.O_APPEND, 0600)
	if err != nil {
		log.Fatal(err)
	}
}

func (f *fixtures) receipt(user string, event string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	id, ok := f.sessions[user]
	if !ok || id <= 0 {
		log.Fatal("receipt without prior cart observation")
	}
	if err := json.NewEncoder(receipts).Encode(map[string]any{"session": id, "event": event}); err != nil {
		log.Fatal(err)
	}
	if err := receipts.Sync(); err != nil {
		log.Fatal(err)
	}
}

func (f *fixtures) settle(ctx context.Context, req any, handler grpc.UnaryHandler, user string) (any, error) {
	key := probeCase(user)
	f.receipt(user, "received")
	var resp any
	var err error
	if key != "R01" {
		resp, err = handler(ctx, req)
		if err == nil {
			f.receipt(user, "posted")
		}
	}
	if key == "R01" || key == "R02" {
		resp, err = nil, status.Error(codes.Unavailable, "temporary failure")
	}
	f.record("paymentservice.Charge", "", -1, err)
	return resp, err
}

func (f *fixtures) postOrder(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
	if info.FullMethod == pb.PaymentService_Charge_FullMethodName && receipts == nil {
		return handler(ctx, req)
	}
	users := metadata.ValueFromIncomingContext(ctx, "x-lab-post-order")
	if len(users) != 1 {
		if info.FullMethod == pb.PaymentService_Charge_FullMethodName {
			return nil, status.Error(codes.FailedPrecondition, "missing synthetic session")
		}
		return handler(ctx, req)
	}
	var method, key string
	switch info.FullMethod {
	case pb.PaymentService_Charge_FullMethodName:
		return f.settle(ctx, req, handler, users[0])
	case pb.ShippingService_GetQuote_FullMethodName:
		method, key = "shippingservice.GetQuote", "P01"
	case pb.ShippingService_ShipOrder_FullMethodName:
		method, key = "shippingservice.ShipOrder", "P02"
	case pb.CurrencyService_GetSupportedCurrencies_FullMethodName:
		method, key = "currencyservice.GetSupportedCurrencies", "P03"
	default:
		return handler(ctx, req)
	}
	var resp any
	var err error
	if probeCase(users[0]) == key {
		err = status.Error(codes.Unavailable, "temporary failure")
	} else {
		resp, err = handler(ctx, req)
	}
	f.record(method, users[0], -1, err)
	return resp, err
}
