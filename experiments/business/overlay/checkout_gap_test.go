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
	order  trace.SpanID
	arm    int
	start  time.Time
	points []int64
	events bool
}

func (trial *gapTrial) mark(ctx context.Context, stage int) error {
	trial.mu.Lock()
	defer trial.mu.Unlock()
	sc := trace.SpanContextFromContext(ctx)
	if len(trial.points) != stage || !sc.IsValid() || sc.TraceID() != trial.root {
		return fmt.Errorf("unverified checkout time point")
	}
	stamp := time.Now()
	now := stamp.Sub(trial.start).Nanoseconds()
	if stage > 0 && now < trial.points[stage-1] {
		return fmt.Errorf("invalid monotonic offset")
	}
	trial.points = append(trial.points, now)
	if trial.events && stage >= 2 && stage <= 5 {
		trace.SpanFromContext(ctx).AddEvent(gapEventNames[stage-2], trace.WithTimestamp(stamp))
	}
	if stage >= 2 && stage <= 5 && trial.arm == stage-1 {
		time.Sleep(50 * time.Millisecond)
	}
	return nil
}

func lastConversion(method string, req any) bool {
	return method == pb.CurrencyService_Convert_FullMethodName && req.(*pb.CurrencyConversionRequest).From.GetUnits() == 2
}

var gapEventNames = [...]string{"conversion.ready", "checkout.converted", "checkout.charging", "charge.received"}

type gapMode struct {
	brackets, events bool
	setup            func() func(*gapTrial) []int64
}

func TestCheckoutGap(t *testing.T)      { gapPanel(t, gapMode{}) }
func TestCheckoutBrackets(t *testing.T) { gapPanel(t, gapMode{brackets: true}) }

// The conversion client covers [0,3], its server [1,2]. Charge covers
// [4,7] at checkout and [5,6] at the receiver. Only [2,5] is the target.
func gapPanel(t *testing.T, mode gapMode) {
	var active atomic.Pointer[gapTrial]
	server := func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handle grpc.UnaryHandler) (any, error) {
		trial := active.Load()
		var start int
		switch {
		case lastConversion(info.FullMethod, req):
			start = 1
		case info.FullMethod == pb.PaymentService_Charge_FullMethodName:
			start = 5
		default:
			return handle(ctx, req)
		}
		if err := trial.mark(ctx, start); err != nil {
			return nil, err
		}
		resp, err := handle(ctx, req)
		if err == nil {
			err = trial.mark(ctx, start+1)
		}
		return resp, err
	}
	client := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		trial := active.Load()
		var start int
		switch {
		case lastConversion(method, req):
			start = 0
		case method == pb.PaymentService_Charge_FullMethodName:
			start = 4
		default:
			return invoke(ctx, method, req, reply, cc, opts...)
		}
		if err := trial.mark(ctx, start); err != nil {
			return err
		}
		if err := invoke(ctx, method, req, reply, cc, opts...); err != nil {
			return err
		}
		return trial.mark(ctx, start+3)
	}
	svc := contextCheckout(t, server, client)
	var record func(*gapTrial) []int64
	if mode.setup != nil {
		record = mode.setup()
	}
	run := func(arm int) []int64 {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		ctx, span := otel.Tracer("lab").Start(ctx, "PlaceOrder")
		trial := &gapTrial{root: span.SpanContext().TraceID(), order: span.SpanContext().SpanID(), arm: arm, events: mode.events}
		trial.start = time.Now()
		active.Store(trial)
		result, err := svc.PlaceOrder(ctx, sameOrder())
		endErr := trial.mark(ctx, 8)
		span.End()
		if !validOrder(result, err) || endErr != nil {
			t.Fatal("incomplete order timing")
		}
		if record != nil {
			return append(trial.points, record(trial)...)
		}
		if mode.brackets {
			return trial.points
		}
		p := trial.points
		return []int64{p[2], p[3], p[4], p[5], p[8]}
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
