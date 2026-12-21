// Used only in disposable builds with the loopback OTLP collector.
// Match the pinned local dial settings without tracing the exporter itself.
package main

import (
	"context"
	"time"

	"google.golang.org/grpc"
)

func mustConnCollector(ctx context.Context, conn **grpc.ClientConn, addr string) {
	ctx, cancel := context.WithTimeout(ctx, time.Second*3)
	defer cancel()
	var err error
	*conn, err = grpc.DialContext(ctx, addr, grpc.WithInsecure())
	if err != nil {
		panic(err)
	}
}
