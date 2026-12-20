//go:build go1.25

// Multi-line orders on a virtual clock. The full SDK tap is for validation;
// only direct children belong to the visible order trace.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"path"
	"strings"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
)

type componentStep struct {
	method         string
	inside, before int // virtual milliseconds
}

func componentPlan(n, profile int) []componentStep {
	steps := []componentStep{{method: "GetCart", inside: 4}}
	for range n {
		steps = append(steps, componentStep{method: "GetProduct", inside: 40}, componentStep{method: "Convert", inside: 7})
	}
	last, quote, shipping, charge := len(steps)-2, len(steps), len(steps)+1, len(steps)+2
	steps = append(steps, componentStep{method: "GetQuote", inside: 5}, componentStep{method: "Convert", inside: 7},
		componentStep{method: "Charge", inside: 6}, componentStep{method: "ShipOrder"},
		componentStep{method: "EmptyCart"}, componentStep{method: "SendOrderConfirmation"})
	switch profile {
	case 0, 1: // independent reference and unchanged order
	case 2:
		steps[0].inside += 120
	case 3:
		steps[last].inside += 120
	case 4:
		for i := range n {
			steps[2*i+1].inside += 120 / n
		}
		steps[charge].inside += 80
	case 5:
		steps[charge].inside += 60
	case 6:
		steps[quote].inside += 90
	case 7:
		for i := range steps {
			if steps[i].method == "Convert" {
				steps[i].inside += 120 / (n + 1)
			}
		}
	case 8:
		steps[shipping].inside += 120
	case 9:
		steps[last].inside += 120
		steps[charge].inside += 120
	case 10:
		steps[shipping].before = 120
	case 11, 12:
		steps[last].inside += 60
		if profile == 11 {
			steps[shipping].inside += 120
		} else {
			steps[shipping].before = 120
		}
	default:
		panic("unknown checkout profile")
	}
	return steps
}

type componentOrder struct {
	Lines int      `json:"lines"`
	Paid  int64    `json:"paid"`
	Calls [][3]any `json:"calls"`
}

func componentItem(i int) *pb.CartItem {
	item := &pb.CartItem{ProductId: fmt.Sprintf("synthetic-%d", i), Quantity: 1}
	if i == 0 {
		item.Quantity = 2
	}
	return item
}

// The receiver checks order and amounts independently of the span recorder.
func componentReceiver(n int, steps []componentStep) grpc.UnaryServerInterceptor {
	var next atomic.Int32
	return func(ctx context.Context, req any, info *grpc.UnaryServerInfo, fn grpc.UnaryHandler) (any, error) {
		i := int(next.Add(1)) - 1
		if i >= len(steps) || path.Base(info.FullMethod) != steps[i].method {
			return nil, fmt.Errorf("unexpected checkout RPC")
		}
		time.Sleep(time.Duration(steps[i].inside) * time.Millisecond)
		switch arg := req.(type) {
		case *pb.GetCartRequest:
			cart := &pb.Cart{UserId: arg.UserId}
			for j := range n {
				cart.Items = append(cart.Items, componentItem(j))
			}
			return cart, nil
		case *pb.GetProductRequest:
			if arg.Id != componentItem((i-1)/2).ProductId {
				return nil, fmt.Errorf("wrong item lookup")
			}
		case *pb.CurrencyConversionRequest:
			units := int64(5)
			if i == 2*n+2 {
				units = 2
			}
			if arg.From.GetUnits() != units || arg.From.GetCurrencyCode() != "USD" || arg.From.GetNanos() != 0 || arg.ToCode != "USD" {
				return nil, fmt.Errorf("unexpected conversion")
			}
		case *pb.ChargeRequest:
			if arg.GetCreditCard() != nil || arg.Amount.GetCurrencyCode() != "USD" || arg.Amount.GetUnits() != int64(5*(n+1)+2) || arg.Amount.GetNanos() != 0 {
				return nil, fmt.Errorf("unexpected synthetic total")
			}
			return &pb.ChargeResponse{TransactionId: "fixture"}, nil
		}
		return fn(ctx, req)
	}
}

func componentMarkers(t *testing.T, out *bytes.Buffer, start, end time.Time) time.Time {
	t.Helper()
	decoder := json.NewDecoder(out)
	var stamps [3]time.Time
	for i, prefix := range []string{"[PlaceOrder] user_id=\"", "payment went through (transaction_id: ", "order confirmation email sent to \""} {
		var row struct {
			Timestamp         time.Time
			Severity, Message string
		}
		if decoder.Decode(&row) != nil || row.Severity != "info" || !strings.HasPrefix(row.Message, prefix) {
			t.Fatal("unexpected order marker")
		}
		stamps[i] = row.Timestamp
	}
	if decoder.Decode(new(any)) != io.EOF || !stamps[0].Equal(start) || !stamps[2].Equal(end) {
		t.Fatal("inconsistent checkout times")
	}
	return stamps[1]
}

func componentCalls(t *testing.T, rec *gapRecorder, order trace.SpanContext, steps []componentStep, start, paid time.Time) [][3]any {
	t.Helper()
	rec.mu.Lock()
	defer rec.mu.Unlock()
	var clients []sdktrace.ReadOnlySpan
	servers := map[trace.SpanID]sdktrace.ReadOnlySpan{}
	seen := map[trace.SpanID]bool{order.SpanID(): true}
	for _, sp := range rec.rows {
		sc, p := sp.SpanContext(), sp.Parent()
		if !sc.IsValid() || seen[sc.SpanID()] || sp.Status().Code == codes.Error {
			t.Fatal("invalid RPC span")
		}
		seen[sc.SpanID()] = true
		if sp.SpanKind() == trace.SpanKindClient {
			clients = append(clients, sp)
		} else {
			if !p.IsValid() || !p.IsRemote() || p.TraceID() != sc.TraceID() || servers[p.SpanID()] != nil {
				t.Fatal("wrong remote parent")
			}
			servers[p.SpanID()] = sp
		}
	}
	if len(steps) != len(clients) || len(steps) != len(servers) {
		t.Fatal("unexpected RPC count")
	}
	cursor := start
	var calls [][3]any
	for i, c := range clients {
		sc, p := c.SpanContext(), c.Parent()
		s := servers[sc.SpanID()]
		if s == nil || s.SpanContext().TraceID() != sc.TraceID() || s.Name() != c.Name() || path.Base(c.Name()) != steps[i].method {
			t.Fatal("mismatched RPC spans")
		}
		linked := sc.TraceID() == order.TraceID() && p.TraceID() == order.TraceID() && p.SpanID() == order.SpanID() && !p.IsRemote()
		if !linked && (steps[i].method != "Convert" || p.IsValid() || sc.TraceID() == order.TraceID()) {
			t.Fatal("unexpected client parent")
		}
		cursor = cursor.Add(time.Duration(steps[i].before) * time.Millisecond)
		if !cursor.Equal(c.StartTime()) || !cursor.Equal(s.StartTime()) {
			t.Fatal("unexpected RPC start")
		}
		cursor = cursor.Add(time.Duration(steps[i].inside) * time.Millisecond)
		if !cursor.Equal(c.EndTime()) || !cursor.Equal(s.EndTime()) || (steps[i].method == "Charge" && !cursor.Equal(paid)) {
			t.Fatal("unexpected RPC end")
		}
		calls = append(calls, [3]any{c.StartTime().Sub(start).Milliseconds(), c.EndTime().Sub(start).Milliseconds(), linked})
	}
	return calls
}

func componentTrial(t *testing.T, n, profile int) componentOrder {
	t.Helper()
	steps := componentPlan(n, profile)
	before := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		// This client interceptor wraps otelgrpc, so this wait stays outside its span.
		if lastConversion(method, req) {
			time.Sleep(time.Duration(steps[2*n+2].before) * time.Millisecond)
		}
		return invoke(ctx, method, req, reply, cc, opts...)
	}
	svc := contextCheckout(t, componentReceiver(n, steps), before)
	rec := new(gapRecorder)
	otel.GetTracerProvider().(*sdktrace.TracerProvider).RegisterSpanProcessor(rec)
	var out bytes.Buffer
	log.SetOutput(&out)
	defer log.SetOutput(io.Discard)
	ctx, span := otel.Tracer("lab").Start(context.Background(), "PlaceOrder")
	start := time.Now()
	resp, err := svc.PlaceOrder(ctx, sameOrder())
	end := time.Now()
	span.End()
	order := resp.GetOrder()
	if err != nil || order.GetOrderId() == "" || len(order.GetItems()) != n || order.GetShippingCost().GetUnits() != 2 || order.GetShippingTrackingId() != "fixture" {
		t.Fatal("incomplete order")
	}
	for i, line := range order.Items {
		item := componentItem(i)
		if line.GetItem().GetProductId() != item.ProductId || line.GetItem().GetQuantity() != item.Quantity || line.GetCost().GetUnits() != 5 {
			t.Fatal("unexpected item or quantity")
		}
	}
	paid := componentMarkers(t, &out, start, end)
	return componentOrder{Lines: len(order.Items), Paid: paid.Sub(start).Milliseconds(), Calls: componentCalls(t, rec, span.SpanContext(), steps, start, paid)}
}

func TestCheckoutComponents(t *testing.T) {
	var rows []componentOrder
	for _, n := range []int{1, 3} {
		for profile := range 13 {
			synctest.Test(t, func(t *testing.T) {
				rows = append(rows, componentTrial(t, n, profile))
			})
		}
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("invalid checkout timing output")
	}
	fmt.Println("CHECKOUT_COMPONENTS", string(data))
}
