// In-memory arrival evidence, independent of the server span lifecycle.
// Only fixed categories and counts leave this synthetic test process.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/stats"
)

type arrivalMark struct {
	trace  trace.TraceID
	parent trace.SpanID
}

type arrivalSlot struct{ seen atomic.Bool }
type arrivalKey struct{ owner *arrivalProbe }

type arrivalProbe struct {
	receiver                                     string
	inbox                                        chan arrivalMark
	total, missing, dropped, duplicate, unscoped atomic.Int32
	linked                                       bool
}

func newArrivalProbe(capacity int) *arrivalProbe {
	return &arrivalProbe{receiver: "unknown", inbox: make(chan arrivalMark, capacity)}
}

// Called only before Serve. Never use the requested method as the receiver.
func (p *arrivalProbe) register(services map[string]grpc.ServiceInfo) {
	p.receiver = "unknown"
	if len(services) != 1 {
		return
	}
	for name := range services {
		switch name {
		case pb.ShippingService_ServiceDesc.ServiceName:
			p.receiver = "shippingservice"
		case pb.PaymentService_ServiceDesc.ServiceName:
			p.receiver = "paymentservice"
		case pb.RecommendationService_ServiceDesc.ServiceName:
			p.receiver = "recommendationservice"
		}
	}
}

// Require a single sampled v00 traceparent. An ambient context is not a
// substitute. Trace identity is a join key, not proof of sender identity.
func arrivalParent(md metadata.MD) (arrivalMark, bool) {
	var raw string
	for k, v := range md {
		if strings.EqualFold(k, "traceparent") {
			if k != "traceparent" || len(v) != 1 || len(v[0]) != 55 {
				return arrivalMark{}, false
			}
			raw = v[0]
		}
	}
	if !strings.HasPrefix(raw, "00-") || raw[35] != '-' || raw[52:] != "-01" {
		return arrivalMark{}, false
	}
	tid, e := trace.TraceIDFromHex(raw[3:35])
	sid, f := trace.SpanIDFromHex(raw[36:52])
	if e != nil || f != nil || !tid.IsValid() || !sid.IsValid() {
		return arrivalMark{}, false
	}
	return arrivalMark{tid, sid}, true
}

func (*arrivalProbe) TagConn(ctx context.Context, _ *stats.ConnTagInfo) context.Context { return ctx }
func (*arrivalProbe) HandleConn(context.Context, stats.ConnStats)                       {}
func (p *arrivalProbe) TagRPC(ctx context.Context, info *stats.RPCTagInfo) context.Context {
	if info == nil || info.FullMethodName != pb.ShippingService_GetQuote_FullMethodName {
		return ctx
	}
	return context.WithValue(ctx, arrivalKey{p}, &arrivalSlot{})
}

func (p *arrivalProbe) HandleRPC(ctx context.Context, event stats.RPCStats) {
	h, ok := event.(*stats.InHeader)
	if !ok || h == nil || h.Client || h.FullMethod != pb.ShippingService_GetQuote_FullMethodName {
		return
	}
	slot, ok := ctx.Value(arrivalKey{p}).(*arrivalSlot)
	if !ok {
		p.unscoped.Add(1)
		return
	}
	if !slot.seen.CompareAndSwap(false, true) {
		p.duplicate.Add(1)
		return
	}
	p.total.Add(1)
	mark, valid := arrivalParent(h.Header)
	if !valid {
		p.missing.Add(1)
		return
	}
	select {
	case p.inbox <- mark:
	default:
		p.dropped.Add(1)
	}
}

func (p *arrivalProbe) check(t *testing.T, caller trace.SpanContext) {
	t.Helper()
	if p.total.Load() != 1 || p.duplicate.Load() != 0 || p.unscoped.Load() != 0 || p.receiver == "unknown" {
		t.Fatal("invalid arrival")
	}
	if cap(p.inbox) == 0 {
		if p.dropped.Load() != 1 || p.missing.Load() != 0 {
			t.Fatal("unaccounted queue loss")
		}
		return
	}
	if len(p.inbox) != 1 || p.dropped.Load() != 0 || p.missing.Load() != 0 {
		t.Fatal("missing header")
	}
	mark := <-p.inbox
	p.linked = mark.trace == caller.TraceID() && mark.parent == caller.SpanID()
	if !p.linked {
		t.Fatal("unmatched header")
	}
}

func arrivalControls(t *testing.T) []int32 {
	const method = pb.ShippingService_GetQuote_FullMethodName
	const raw = "00-11111111111111111111111111111111-2222222222222222-01"
	head := func(md metadata.MD) *stats.InHeader { return &stats.InHeader{FullMethod: method, Header: md} }
	tag := &stats.RPCTagInfo{FullMethodName: method}
	p := newArrivalProbe(2)
	valid := metadata.Pairs("traceparent", raw)
	ctx := trace.ContextWithRemoteSpanContext(context.Background(), trace.NewSpanContext(trace.SpanContextConfig{
		TraceID: trace.TraceID{1}, SpanID: trace.SpanID{1}, Remote: true, TraceFlags: trace.FlagsSampled,
	}))
	p.HandleRPC(ctx, head(valid))
	p.HandleRPC(p.TagRPC(ctx, tag), &stats.InHeader{Client: true, FullMethod: method, Header: valid})
	p.HandleRPC(p.TagRPC(ctx, tag), &stats.InHeader{FullMethod: "/other/Method", Header: valid})
	for _, md := range []metadata.MD{
		nil, metadata.Pairs("traceparent", raw, "traceparent", raw),
		metadata.Pairs("traceparent", raw[:53]+"00"), metadata.Pairs("traceparent", raw+" "),
		metadata.Pairs("traceparent", raw[:3]+strings.Repeat("0", 32)+raw[35:]),
		metadata.Pairs("traceparent", raw[:36]+strings.Repeat("0", 16)+raw[52:]),
		metadata.MD{"traceparent": {raw}, "Traceparent": {raw}},
		metadata.Pairs("traceparent", "01"+raw[2:]),
		metadata.Pairs("traceparent", raw[:36]+"x"+raw[37:]),
	} {
		p.HandleRPC(p.TagRPC(ctx, tag), head(md))
	}
	// Concurrent duplicate observations for one slot cannot be counted as
	// separate requests. Two other slots reuse the same propagated identity.
	var wg sync.WaitGroup
	shared := p.TagRPC(ctx, tag)
	for i := 0; i < 16; i++ {
		wg.Add(1)
		go func() { defer wg.Done(); p.HandleRPC(shared, head(valid)) }()
	}
	wg.Wait()
	p.HandleRPC(p.TagRPC(ctx, tag), head(valid))
	p.HandleRPC(p.TagRPC(ctx, tag), head(valid))
	if len(p.inbox) != 2 || <-p.inbox != <-p.inbox {
		t.Fatal("expected two distinct arrivals with identical parents")
	}
	p.register(map[string]grpc.ServiceInfo{pb.PaymentService_ServiceDesc.ServiceName: {}, pb.ShippingService_ServiceDesc.ServiceName: {}})
	if p.receiver != "unknown" {
		t.Fatal("ambiguous registration")
	}
	return []int32{p.total.Load(), p.missing.Load(), p.dropped.Load(), p.duplicate.Load(), p.unscoped.Load()}
}

type receiptPanel struct {
	Traces          []quoteSpanRow
	Registry        []string
	Linked, Dropped int
	Controls        []int32
}

func TestCartArrival(t *testing.T) {
	result := receiptPanel{Controls: arrivalControls(t)}
	for _, arm := range []string{"plain", "outer", "inner", "stats", "unsampled", "detached"} {
		for _, trial := range []string{"payment", "recommendation", "interceptor", "handler", "ok"} {
			baseline := quoteSpanTrial(t, trial, arm)
			for _, size := range []int{1, 0} {
				p := newArrivalProbe(size)
				actual := quoteSpanTrial(t, trial, arm, p)
				if actual != baseline {
					t.Fatal("observation changed client or server evidence")
				}
				if p.linked {
					result.Linked++
				}
				result.Dropped += int(p.dropped.Load())
				if size == 1 {
					result.Registry = append(result.Registry, p.receiver)
				}
			}
			result.Traces = append(result.Traces, baseline)
		}
	}
	data, err := json.Marshal(result)
	if err != nil {
		t.Fatal("cannot encode observations")
	}
	fmt.Println("CART_ARRIVAL", string(data))
}
