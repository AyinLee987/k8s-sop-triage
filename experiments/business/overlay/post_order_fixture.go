// Only registered on the in-process lab's loopback fixture. Preserve the
// existing cart, charge and email records. Add only these three RPC outcomes.
package main

import (
	"context"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

func (f *fixtures) postOrder(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
	users := metadata.ValueFromIncomingContext(ctx, "x-lab-post-order")
	if len(users) != 1 {
		return handler(ctx, req)
	}
	var method, key string
	switch info.FullMethod {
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
