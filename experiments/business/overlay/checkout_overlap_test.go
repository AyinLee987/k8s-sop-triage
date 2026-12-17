// Receiver trace equality is projected to small within-batch aliases.
// The independent truth comes from barriers around real PlaceOrder calls.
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

const width = 5

type overlapBatch struct {
	ctx    context.Context
	parked chan chan struct{}
	mu     sync.Mutex
	events []trace.TraceID
}

func (b *overlapBatch) receive(ctx context.Context, method string) error {
	switch method {
	case pb.CurrencyService_Convert_FullMethodName, pb.ShippingService_GetQuote_FullMethodName, pb.PaymentService_Charge_FullMethodName:
	default:
		return nil
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	n := len(b.events)
	want := pb.CurrencyService_Convert_FullMethodName
	if n >= width*3 {
		want = pb.PaymentService_Charge_FullMethodName
	} else if n%3 == 1 {
		want = pb.ShippingService_GetQuote_FullMethodName
	}
	sc := trace.SpanContextFromContext(ctx)
	if n >= width*4 || method != want || !sc.IsValid() {
		return fmt.Errorf("unexpected receiver event")
	}
	b.events = append(b.events, sc.TraceID())
	return nil
}

// The client interceptor holds each successful shipping conversion response
// before returning it to checkout. No scheduling key reaches the RPC.
func (b *overlapBatch) park() error {
	gate := make(chan struct{})
	select {
	case b.parked <- gate:
	case <-b.ctx.Done():
		return b.ctx.Err()
	}
	select {
	case <-gate:
		return nil
	case <-b.ctx.Done():
		return b.ctx.Err()
	}
}

type overlapResult struct {
	Shared  bool       `json:"shared"`
	Release [width]int `json:"release"`
	Aliases []int      `json:"aliases"`
}

func overlapTrial(t *testing.T, svc *checkoutService, active *atomic.Pointer[overlapBatch], order [width]int, shared bool) overlapResult {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	tracer := otel.Tracer("lab")
	if shared {
		parent, span := tracer.Start(ctx, "Batch")
		defer span.End()
		ctx = parent
	}
	b := &overlapBatch{ctx: ctx, parked: make(chan chan struct{})}
	active.Store(b)
	var roots [width]trace.TraceID
	var gates [width]chan struct{}
	var done [width]chan bool
	for i := range width {
		call, span := tracer.Start(ctx, "PlaceOrder")
		roots[i] = span.SpanContext().TraceID()
		done[i] = make(chan bool, 1)
		go func() {
			defer span.End()
			done[i] <- validOrder(svc.PlaceOrder(call, sameOrder()))
		}()
		// Exactly one order at a time enters its preparation phase. All five
		// are in flight before the first order may start its Charge.
		select {
		case gates[i] = <-b.parked:
		case <-done[i]:
			t.Fatal("order finished before reaching barrier")
		case <-ctx.Done():
			t.Fatal("missing currency response")
		}
	}
	for _, i := range order {
		close(gates[i])
		select {
		case ok := <-done[i]:
			if !ok {
				t.Fatal("bad controlled order result")
			}
		case <-ctx.Done():
			t.Fatal("missing order completion")
		}
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if len(b.events) != 4*width {
		t.Fatal("incomplete order batch")
	}
	aliases := map[trace.TraceID]int{}
	var events []int
	for _, id := range b.events {
		if aliases[id] == 0 {
			aliases[id] = len(aliases) + 1
		}
		events = append(events, aliases[id])
	}
	for i, k := range order {
		if b.events[3*k+1] != roots[k] || b.events[3*width+i] != roots[k] {
			t.Fatal("quote or payment left the order trace")
		}
	}
	return overlapResult{shared, order, events}
}

func TestCheckoutOverlap(t *testing.T) {
	var active atomic.Pointer[overlapBatch]
	server := func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handle grpc.UnaryHandler) (any, error) {
		if err := active.Load().receive(ctx, info.FullMethod); err != nil {
			return nil, err
		}
		return handle(ctx, req)
	}
	client := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		err := invoke(ctx, method, req, reply, cc, opts...)
		if err == nil && method == pb.CurrencyService_Convert_FullMethodName && req.(*pb.CurrencyConversionRequest).From.GetUnits() == 2 {
			return active.Load().park()
		}
		return err
	}
	svc := contextCheckout(t, server, client)
	var results []overlapResult
	var explore func([width]int, int, uint)
	explore = func(order [width]int, i int, used uint) {
		if i == width {
			for _, shared := range []bool{false, true} {
				results = append(results, overlapTrial(t, svc, &active, order, shared))
			}
			return
		}
		for k := range width {
			if used&(1<<k) == 0 {
				order[i] = k
				explore(order, i+1, used|(1<<k))
			}
		}
	}
	explore([width]int{}, 0, 0)
	raw, err := json.Marshal(results)
	if err != nil {
		t.Fatal("could not serialize order comparisons")
	}
	fmt.Println("ORDER_OVERLAP", string(raw))
}
