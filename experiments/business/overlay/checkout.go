// Only the synthetic probe may exercise a temporary lab fault.
package main

import (
	"context"
	"os"
	"strconv"
	"strings"
	"time"
)

func probeCase(user string) string {
	path := os.Getenv("BOUTIQUE_PROBE_CONTROL")
	if path == "" || !strings.HasPrefix(user, "b05e0001-") {
		return ""
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	key, stamp, _ := strings.Cut(string(data), " ")
	start, err := strconv.ParseInt(stamp, 10, 64)
	now := time.Now().Unix()
	if err != nil || start > now || start <= now-60 {
		return ""
	}
	return key
}

func (cs *checkoutService) finishCart(ctx context.Context, user, order string) {
	switch probeCase(user) {
	case "B01":
		return
	case "B02":
		user = order
	}
	_ = cs.emptyUserCart(ctx, user)
}
