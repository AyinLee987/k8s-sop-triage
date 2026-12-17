// Collect SDK boundaries independently of the order marker offsets.
// Never export IDs, absolute timestamps, attributes or request values.
package main

import (
	"context"
	"path"
	"sync"
	"testing"

	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
)

type gapRecorder struct {
	mu   sync.Mutex
	rows []sdktrace.ReadOnlySpan
}

func (*gapRecorder) OnStart(context.Context, sdktrace.ReadWriteSpan) {}
func (*gapRecorder) Shutdown(context.Context) error                  { return nil }
func (*gapRecorder) ForceFlush(context.Context) error                { return nil }

func (r *gapRecorder) OnEnd(span sdktrace.ReadOnlySpan) {
	if span.SpanKind() != trace.SpanKindClient && span.SpanKind() != trace.SpanKindServer {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.rows = append(r.rows, span)
}

// Serial fixture only. Pick the conversion between GetQuote and Charge
// by completed client call order, then link receivers by remote parents.
func (r *gapRecorder) offsets(t *testing.T, trial *gapTrial) []int64 {
	t.Helper()
	r.mu.Lock()
	defer r.mu.Unlock()
	calls := []string{"GetCart", "GetProduct", "Convert", "GetQuote", "Convert", "Charge", "ShipOrder", "EmptyCart", "SendOrderConfirmation"}
	clients := []sdktrace.ReadOnlySpan{}
	receivers := map[trace.SpanID]sdktrace.ReadOnlySpan{}
	seen := map[trace.SpanID]bool{trial.order: true}
	for _, row := range r.rows {
		sc, p := row.SpanContext(), row.Parent()
		if !sc.IsValid() || !p.IsValid() || sc.TraceID() != trial.root || p.TraceID() != trial.root || seen[sc.SpanID()] {
			t.Fatal("unexpected order trace or duplicate span")
		}
		seen[sc.SpanID()] = true
		if row.SpanKind() == trace.SpanKindClient {
			if p.IsRemote() || p.SpanID() != trial.order {
				t.Fatal("wrong checkout parent")
			}
			clients = append(clients, row)
		} else {
			if !p.IsRemote() || receivers[p.SpanID()] != nil {
				t.Fatal("invalid receiver parent")
			}
			receivers[p.SpanID()] = row
		}
	}
	r.rows = nil
	if len(clients) != len(calls) || len(receivers) != len(calls) {
		t.Fatal("wrong number of RPCs")
	}
	var times []int64
	for i, c := range clients {
		s := receivers[c.SpanContext().SpanID()]
		if s == nil || path.Base(c.Name()) != calls[i] || c.Name() != s.Name() {
			t.Fatal("inconsistent serial RPC pair")
		}
		if i == 4 || i == 5 {
			times = append(times, c.StartTime().Sub(trial.start).Nanoseconds(), s.StartTime().Sub(trial.start).Nanoseconds(),
				s.EndTime().Sub(trial.start).Nanoseconds(), c.EndTime().Sub(trial.start).Nanoseconds())
		}
	}
	return times
}

func TestCheckoutSpans(t *testing.T) {
	gapPanel(t, true, func() func(*gapTrial) []int64 {
		recorder := new(gapRecorder)
		otel.GetTracerProvider().(*sdktrace.TracerProvider).RegisterSpanProcessor(recorder)
		return func(trial *gapTrial) []int64 { return recorder.offsets(t, trial) }
	})
}
