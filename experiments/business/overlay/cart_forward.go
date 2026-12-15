// Only in this local fixture. Do not forward arbitrary caller metadata.
package main

import (
	"context"

	"google.golang.org/grpc/metadata"
)

func forwardOrder(ctx context.Context) context.Context {
	for _, id := range metadata.ValueFromIncomingContext(ctx, "x-lab-cart-order") {
		ctx = metadata.AppendToOutgoingContext(ctx, "x-lab-cart-order", id)
	}
	return ctx
}
