// Joint grpc-go attempt observations for the GetQuote fixtures.
package main

import (
	"context"
	"sync"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/stats"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/tap"
)

const attemptMethod = pb.ShippingService_GetQuote_FullMethodName

// This fixture expects up to three attempts. Absent does not by itself mean first.
func attemptPrevious(md metadata.MD) string {
	v, ok := md["grpc-previous-rpc-attempts"]
	if !ok {
		return "absent"
	}
	if len(v) == 1 && (v[0] == "1" || v[0] == "2") {
		return v[0]
	}
	return "invalid"
}

type attemptKey struct{}
type attemptSlot struct {
	started, ended bool
	// Client-side initial header (H) and trailer (T), without the metadata itself.
	response string
}
type attemptStats struct {
	mu                      sync.Mutex
	slots                   []*attemptSlot
	outcomes, headers, taps []string
	conns                   int
	invalid                 bool
	observeResponse         bool
}

func (*attemptStats) TagConn(ctx context.Context, _ *stats.ConnTagInfo) context.Context { return ctx }
func (s *attemptStats) HandleConn(_ context.Context, e stats.ConnStats) {
	if _, ok := e.(*stats.ConnBegin); ok {
		s.mu.Lock()
		defer s.mu.Unlock()
		s.conns++
	}
}
func (s *attemptStats) TagRPC(ctx context.Context, info *stats.RPCTagInfo) context.Context {
	s.mu.Lock()
	defer s.mu.Unlock()
	if info.FullMethodName != attemptMethod {
		s.invalid = true
	}
	slot := &attemptSlot{}
	s.slots = append(s.slots, slot)
	return context.WithValue(ctx, attemptKey{}, slot)
}
func (s *attemptStats) HandleRPC(ctx context.Context, e stats.RPCStats) {
	s.mu.Lock()
	defer s.mu.Unlock()
	slot := ctx.Value(attemptKey{}).(*attemptSlot)
	switch msg := e.(type) {
	case *stats.Begin:
		if msg.Client {
			if slot.started || msg.IsTransparentRetryAttempt {
				s.invalid = true
			}
			slot.started = true
		}
	case *stats.End:
		if msg.Client {
			if !slot.started || slot.ended {
				s.invalid = true
			}
			slot.ended = true
			s.outcomes = append(s.outcomes, status.Code(msg.Error).String())
		}
	case *stats.InHeader:
		if msg.Client {
			if !s.observeResponse {
				return
			}
			if !slot.started || slot.ended || slot.response != "" {
				s.invalid = true
			}
			slot.response = "H"
		} else {
			if msg.FullMethod != attemptMethod || slot.started {
				s.invalid = true
			}
			slot.started = true
			s.headers = append(s.headers, attemptPrevious(msg.Header))
		}
	case *stats.InTrailer:
		if msg.Client && s.observeResponse {
			if !slot.started || slot.ended || (slot.response != "" && slot.response != "H") {
				s.invalid = true
			}
			slot.response += "T"
		}
	}
}
func (s *attemptStats) tap(ctx context.Context, info *tap.Info) (context.Context, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if info.FullMethodName != attemptMethod {
		s.invalid = true
	}
	s.taps = append(s.taps, attemptPrevious(info.Header))
	return ctx, nil
}

// A single server arrival cannot exclude a failed attempt before arrival.
func (s *attemptStats) singleClient(code string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return !s.invalid && len(s.slots) == 1 && s.slots[0].started && s.slots[0].ended &&
		len(s.outcomes) == 1 && s.outcomes[0] == code
}
