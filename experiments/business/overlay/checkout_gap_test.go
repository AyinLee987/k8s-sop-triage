// The whole checkout and all in-memory dependencies share one monotonic clock.
// Time points are recorded outside any injected wait. Trial names stay local.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
)

type gapTrial struct {
	mu     sync.Mutex
	root   trace.TraceID
	arm    int
	start  time.Time
	points []int64
}

func (trial *gapTrial) mark(ctx context.Context, stage int) error {
	trial.mu.Lock()
	defer trial.mu.Unlock()
	sc := trace.SpanContextFromContext(ctx)
	if len(trial.points) != stage || !sc.IsValid() || sc.TraceID() != trial.root {
		return fmt.Errorf("unverified checkout time point")
	}
	trial.points = append(trial.points, time.Since(trial.start).Nanoseconds())
	if trial.arm == stage+1 {
		time.Sleep(50 * time.Millisecond)
	}
	return nil
}

func lastConversion(method string, req any) bool {
	return method == pb.CurrencyService_Convert_FullMethodName && req.(*pb.CurrencyConversionRequest).From.GetUnits() == 2
}

func TestCheckoutGap(t *testing.T) {
	var active atomic.Pointer[gapTrial]
	server := func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handle grpc.UnaryHandler) (any, error) {
		trial := active.Load()
		if info.FullMethod == pb.PaymentService_Charge_FullMethodName {
			if err := trial.mark(ctx, 3); err != nil {
				return nil, err
			}
		}
		resp, err := handle(ctx, req)
		if err == nil && lastConversion(info.FullMethod, req) {
			err = trial.mark(ctx, 0)
		}
		return resp, err
	}
	client := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		trial := active.Load()
		if method == pb.PaymentService_Charge_FullMethodName {
			if err := trial.mark(ctx, 2); err != nil {
				return err
			}
		}
		err := invoke(ctx, method, req, reply, cc, opts...)
		if err == nil && lastConversion(method, req) {
			err = trial.mark(ctx, 1)
		}
		return err
	}
	svc := contextCheckout(t, server, client)
	run := func(arm int) []int64 {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		ctx, span := otel.Tracer("lab").Start(ctx, "PlaceOrder")
		defer span.End()
		trial := &gapTrial{root: span.SpanContext().TraceID(), arm: arm}
		trial.start = time.Now()
		active.Store(trial)
		result, err := svc.PlaceOrder(ctx, sameOrder())
		if !validOrder(result, err) || trial.mark(ctx, 4) != nil {
			t.Fatal("incomplete order timing")
		}
		return trial.points
	}
	for range 3 {
		run(0)
	}
	var output [][]int64
	for offset := range 5 {
		for pos := range 5 {
			output = append(output, run((pos+offset)%5))
		}
	}
	raw, err := json.Marshal(output)
	if err != nil {
		t.Fatal("invalid timing output")
	}
	fmt.Println("CHECKOUT_GAP", string(raw))
}
