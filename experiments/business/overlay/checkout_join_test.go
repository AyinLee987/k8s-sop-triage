//go:build go1.25

// Two otherwise identical orders use the same in-memory gRPC connection.
// Keep the real orphan conversions: the local receipt is not a trace parent.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"path"
	"sort"
	"sync"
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

type joinKey struct{}
type joinReceipt struct {
	local [][2]time.Time
}

// Only on a temporary checkout copy. Preserve the original TODO's lack
// of parent, deadline and cancellation. The receipt never goes on the wire.
func joinLocal(ctx context.Context) context.Context {
	local := context.TODO()
	if tag, _ := ctx.Value(joinKey{}).(*joinReceipt); tag != nil {
		local = context.WithValue(local, joinKey{}, tag)
	}
	return local
}

type joinTap struct {
	gapRecorder
	// Validation only: correlate a local receipt with the actual SDK
	// callback even if both orders have exactly the same call timestamps.
	receipts map[trace.SpanID]*joinReceipt
}

func (tap *joinTap) OnStart(ctx context.Context, span sdktrace.ReadWriteSpan) {
	if span.SpanKind() == trace.SpanKindClient && path.Base(span.Name()) == "Convert" {
		tag, _ := ctx.Value(joinKey{}).(*joinReceipt)
		tap.mu.Lock()
		tap.receipts[span.SpanContext().SpanID()] = tag
		tap.mu.Unlock()
	}
}

type joinOrder struct {
	Start       int64      `json:"start"`
	ProductEnd  int64      `json:"product_end"`
	QuoteStart  int64      `json:"quote_start"`
	QuoteEnd    int64      `json:"quote_end"`
	ChargeStart int64      `json:"charge_start"`
	Paid        int64      `json:"paid"`
	Local       [][2]int64 `json:"local"`
}

type joinedBatch struct {
	Shared bool         `json:"shared"`
	Orders [2]joinOrder `json:"orders"`
	Loose  [][2]int64   `json:"loose"`
}

func joinReceiver(origin time.Time) grpc.UnaryServerInterceptor {
	waits := map[string]int{"GetCart": 2, "GetProduct": 4, "Convert": 6, "GetQuote": 10, "Charge": 2}
	return func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handle grpc.UnaryHandler) (any, error) {
		method := path.Base(info.FullMethod)
		_, deadline := ctx.Deadline()
		if ctx.Value(joinKey{}) != nil || method == "Convert" && deadline {
			return nil, fmt.Errorf("local order context reached the conversion receiver")
		}
		ms := waits[method]
		// No per-order input: the same receiver rule applies to both requests.
		if lastConversion(info.FullMethod, req) {
			switch time.Since(origin) {
			case 22 * time.Millisecond, 62 * time.Millisecond:
				ms = 128
			case 142 * time.Millisecond, 182 * time.Millisecond:
				ms = 8
			default:
				return nil, fmt.Errorf("unexpected shipping conversion arrival")
			}
		}
		time.Sleep(time.Duration(ms) * time.Millisecond)
		return handle(ctx, req)
	}
}

func joinRun(t *testing.T, shared bool, layout, slow int) joinedBatch {
	var tags [2]joinReceipt
	client := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		if method != pb.CurrencyService_Convert_FullMethodName {
			return invoke(ctx, method, req, reply, cc, opts...)
		}
		tag, _ := ctx.Value(joinKey{}).(*joinReceipt)
		if _, ok := ctx.Deadline(); ok || ctx.Done() != nil || trace.SpanContextFromContext(ctx).IsValid() ||
			(tag != &tags[0] && tag != &tags[1]) {
			return fmt.Errorf("incorrect conversion context")
		}
		shipping := lastConversion(method, req)
		if shipping && tag != &tags[slow] {
			time.Sleep(120 * time.Millisecond)
		}
		// Measure only the inner call. Neither outer delay belongs to it.
		at := time.Now()
		err := invoke(ctx, method, req, reply, cc, opts...)
		tag.local = append(tag.local, [2]time.Time{at, time.Now()})
		if shipping && layout == 1 && tag == &tags[1] {
			time.Sleep(60 * time.Millisecond)
		}
		return err
	}
	origin := time.Now()
	svc := contextCheckout(t, joinReceiver(origin), client)
	tap := &joinTap{gapRecorder: gapRecorder{events: true}, receipts: make(map[trace.SpanID]*joinReceipt)}
	otel.GetTracerProvider().(*sdktrace.TracerProvider).RegisterSpanProcessor(tap)
	tracer := otel.Tracer("lab")
	root := context.Background()
	if shared {
		var parent trace.Span
		root, parent = tracer.Start(root, "Batch")
		defer parent.End()
	}
	var ids [2]trace.SpanContext
	var orders [2]*pb.PlaceOrderResponse
	var wg sync.WaitGroup
	for i := range tags {
		wg.Go(func() {
			if i == 1 && layout == 2 {
				time.Sleep(40 * time.Millisecond)
			}
			ctx, cancel := context.WithTimeout(context.WithValue(root, joinKey{}, &tags[i]), time.Second)
			defer cancel()
			ctx, span := tracer.Start(ctx, "PlaceOrder")
			defer span.End()
			ids[i] = span.SpanContext()
			result, err := svc.PlaceOrder(ctx, sameOrder())
			if validOrder(result, err) {
				orders[i] = result
			}
		})
	}
	wg.Wait()
	if orders[0] == nil || orders[1] == nil || orders[0].Order.OrderId == orders[1].Order.OrderId ||
		(ids[0].TraceID() == ids[1].TraceID()) != shared {
		t.Fatal("unverified checkout pair")
	}
	return tap.verify(t, origin, ids, &tags, trace.SpanContextFromContext(root))
}

// Validate both ends of every RPC before projecting either order. Names,
// request IDs, scheduling labels and trace keys do not leave the process.
func (tap *joinTap) verify(t *testing.T, origin time.Time, ids [2]trace.SpanContext, tags *[2]joinReceipt, parent trace.SpanContext) joinedBatch {
	t.Helper()
	tap.mu.Lock()
	defer tap.mu.Unlock()
	result := joinedBatch{Shared: parent.IsValid()}
	offset := func(at time.Time) int64 {
		d := at.Sub(origin)
		if d < 0 || d%time.Millisecond != 0 {
			t.Fatal("unexpected clock precision")
		}
		return d.Milliseconds()
	}
	seen := map[trace.SpanID]bool{}
	converts := map[trace.TraceID]bool{}
	servers := map[trace.SpanID]sdktrace.ReadOnlySpan{}
	var owners [2]sdktrace.ReadOnlySpan
	var calls [2][]sdktrace.ReadOnlySpan
	for _, row := range tap.rows {
		sc, p := row.SpanContext(), row.Parent()
		if !sc.IsValid() || seen[sc.SpanID()] || row.Status().Code == codes.Error {
			t.Fatal("invalid or duplicate SDK event")
		}
		seen[sc.SpanID()] = true
		switch row.SpanKind() {
		case trace.SpanKindServer:
			if !p.IsValid() || !p.IsRemote() || p.TraceID() != sc.TraceID() || servers[p.SpanID()] != nil {
				t.Fatal("invalid remote parent")
			}
			servers[p.SpanID()] = row
		case trace.SpanKindInternal:
			if row.Name() != "PlaceOrder" || !p.Equal(parent) {
				t.Fatal("wrong order root")
			}
			for i, id := range ids {
				if sc.Equal(id) {
					owners[i] = row
				}
			}
		case trace.SpanKindClient:
			if path.Base(row.Name()) == "Convert" {
				key := sc.TraceID()
				if p.IsValid() || key == ids[0].TraceID() || key == ids[1].TraceID() || converts[key] {
					t.Fatal("conversion unexpectedly linked")
				}
				converts[key] = true
				for i := range tags {
					if tap.receipts[sc.SpanID()] == &tags[i] {
						calls[i] = append(calls[i], row)
					}
				}
				result.Loose = append(result.Loose, [2]int64{offset(row.StartTime()), offset(row.EndTime())})
			} else {
				for i, id := range ids {
					if p.Equal(id) && sc.TraceID() == id.TraceID() {
						calls[i] = append(calls[i], row)
					}
				}
			}
		}
	}
	if len(tap.rows) != 38 || len(servers) != 18 || len(converts) != 4 || len(tap.receipts) != 4 {
		t.Fatal("incomplete batch")
	}
	want := [...]string{"GetCart", "GetProduct", "Convert", "GetQuote", "Convert", "Charge", "ShipOrder", "EmptyCart", "SendOrderConfirmation"}
	for i, owner := range owners {
		if owner == nil || len(calls[i]) != len(want) || len(tags[i].local) != 2 {
			t.Fatal("incomplete order")
		}
		out := &result.Orders[i]
		prev := owner.StartTime()
		out.Start = offset(prev)
		for j, span := range calls[i] {
			s := servers[span.SpanContext().SpanID()]
			start, end := span.StartTime(), span.EndTime()
			if s == nil || s.SpanContext().TraceID() != span.SpanContext().TraceID() ||
				s.Name() != span.Name() || path.Base(span.Name()) != want[j] ||
				!start.Equal(s.StartTime()) || !end.Equal(s.EndTime()) || start.Before(prev) || end.Before(start) {
				t.Fatal("wrong RPC timing or relationship")
			}
			prev = end
			switch j {
			case 1:
				out.ProductEnd = offset(end)
			case 2, 4:
				mark := tags[i].local[len(out.Local)]
				if !mark[0].Equal(start) || !mark[1].Equal(end) {
					t.Fatal("receipt does not bracket SDK call")
				}
				out.Local = append(out.Local, [2]int64{offset(mark[0]), offset(mark[1])})
			case 3:
				out.QuoteStart, out.QuoteEnd = offset(start), offset(end)
			case 5:
				out.ChargeStart, out.Paid = offset(start), offset(end)
			}
		}
		if !owner.EndTime().Equal(prev) || offset(prev) != out.Paid {
			t.Fatal("unexpected checkout tail")
		}
	}
	sort.Slice(result.Loose, func(i, j int) bool {
		a, b := result.Loose[i], result.Loose[j]
		return a[0] < b[0] || a[0] == b[0] && a[1] < b[1]
	})
	return result
}

func TestCheckoutJoin(t *testing.T) {
	var batches []joinedBatch
	for _, shared := range []bool{false, true} {
		for layout := range 3 {
			for slow := range 2 {
				synctest.Test(t, func(t *testing.T) {
					batches = append(batches, joinRun(t, shared, layout, slow))
				})
			}
		}
	}
	data, err := json.Marshal(batches)
	if err != nil {
		t.Fatal("invalid checkout join output")
	}
	fmt.Println("CHECKOUT_JOIN", string(data))
}
