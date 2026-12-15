// Only the two checkout-to-cart RPCs receive this lab marker.
package main

import (
	"context"

	"google.golang.org/grpc/metadata"
)

type cartOrderKey struct{}

func orderCart(ctx context.Context) context.Context {
	id, ok := ctx.Value(cartOrderKey{}).(string)
	if !ok || id == "" {
		panic("missing checkout marker")
	}
	return metadata.AppendToOutgoingContext(ctx, "x-lab-cart-order", id)
}
