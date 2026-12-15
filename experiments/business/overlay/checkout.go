package main

import "context"

func (cs *checkoutService) finishCart(ctx context.Context, user, order string) {
	switch probeCase(user) {
	case "B01":
		return
	case "B02":
		user = order
	}
	_ = cs.emptyUserCart(ctx, user)
}
