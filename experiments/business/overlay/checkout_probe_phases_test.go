//go:build go1.25

// Controlled phase timings, no external addresses or live probe execution.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	health "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
)

type phaseDelay struct {
	dial, dispatch, check int
	fresh                 bool
}

type phaseState struct {
	health.UnimplementedHealthServer
	*bufconn.Listener
	delay                        phaseDelay
	accepted, connected, checked atomic.Int32
}

// Record the underlying accept, then postpone handing the open stream to gRPC.
func (s *phaseState) Accept() (net.Conn, error) {
	c, err := s.Listener.Accept()
	if err == nil {
		s.accepted.Add(1)
		time.Sleep(time.Duration(s.delay.dispatch) * time.Millisecond)
	}
	return c, err
}

func (s *phaseState) dial(ctx context.Context, _ string) (net.Conn, error) {
	if s.delay.dial > 0 {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(time.Duration(s.delay.dial) * time.Millisecond):
		}
	}
	c, err := s.Listener.DialContext(ctx)
	if err == nil {
		s.connected.Add(1)
	}
	return c, err
}

func (s *phaseState) Check(ctx context.Context, _ *health.HealthCheckRequest) (*health.HealthCheckResponse, error) {
	s.checked.Add(1)
	if s.delay.check > 0 {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(time.Duration(s.delay.check) * time.Millisecond):
		}
	}
	return &health.HealthCheckResponse{Status: health.HealthCheckResponse_SERVING}, nil
}

type phaseResult struct {
	State     string `json:"phase"`
	Accepted  int32  `json:"accepted"`
	Connected int32  `json:"connected"`
	Checked   int32  `json:"checked"`
	DialNS    int64  `json:"dial_ns"`
	TotalNS   int64  `json:"total_ns"`
}

func runPhaseTrial(t *testing.T, d phaseDelay) phaseResult {
	t.Helper()
	state := &phaseState{Listener: bufconn.Listen(1 << 20), delay: d}
	server := grpc.NewServer()
	health.RegisterHealthServer(server, state)
	go func() { _ = server.Serve(state) }()
	defer server.Stop()
	start := time.Now()
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	c, err := grpc.DialContext(ctx, "passthrough:///in-memory", grpc.WithBlock(), grpc.WithTransportCredentials(insecure.NewCredentials()), grpc.WithContextDialer(state.dial))
	elapsed := time.Since(start)
	phase := "ready"
	if err != nil {
		if err != context.DeadlineExceeded {
			t.Fatal("unexpected dial result")
		}
		phase = "dial"
	} else {
		defer c.Close()
		if d.fresh {
			var stop context.CancelFunc
			ctx, stop = context.WithTimeout(context.Background(), time.Second)
			defer stop()
		}
		output, err := health.NewHealthClient(c).Check(ctx, &health.HealthCheckRequest{})
		if status.Code(err) == codes.DeadlineExceeded {
			phase = "health"
		} else if err != nil || output.GetStatus() != health.HealthCheckResponse_SERVING {
			t.Fatal("unexpected health check result")
		}
	}
	return phaseResult{phase, state.accepted.Load(), state.connected.Load(), state.checked.Load(), elapsed.Nanoseconds(), time.Since(start).Nanoseconds()}
}

func TestCheckoutProbePhases(t *testing.T) {
	if grpc.Version != "1.71.0" {
		t.Fatal("unverified gRPC version")
	}
	var out []phaseResult
	for _, setting := range []phaseDelay{
		{}, {dial: 1200}, {dispatch: 1200}, {check: 1200},
		{dispatch: 650}, {check: 650}, {dispatch: 650, check: 650},
		{dispatch: 650, check: 650, fresh: true}, {dispatch: 400, check: 400},
	} {
		synctest.Test(t, func(t *testing.T) {
			out = append(out, runPhaseTrial(t, setting))
		})
	}
	data, err := json.Marshal(out)
	if err != nil {
		t.Fatal("unexpected phase results")
	}
	fmt.Println("PROBE_PHASES", string(data))
}
