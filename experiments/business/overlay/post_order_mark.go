// Copied only into local frontend and checkoutservice builds. The original
// HTTP request and RPC payloads stay unchanged. Only probe sessions are tagged.
package main

import (
	"context"
	"strings"

	"google.golang.org/grpc/metadata"
)

func postOrderProbe(ctx context.Context, user string) context.Context {
	if !strings.HasPrefix(user, "b05e0001-") {
		return ctx
	}
	return metadata.AppendToOutgoingContext(ctx, "x-lab-post-order", user)
}
