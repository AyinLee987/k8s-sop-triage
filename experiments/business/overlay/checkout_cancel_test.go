// A single upstream request is cancelled at a controlled point during currency conversion.
// All waits are in a local test server. No cancellation is triggered by the application itself.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"sync/atomic"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

type cancellationResult struct {
	Target         string `json:"target"`
	Phase          string `json:"phase"`
	Reached        int32  `json:"reached"`
	Finished       int32  `json:"finished"`
	Interrupted    int32  `json:"interrupted"`
	ChargeAttempts int32  `json:"charge_attempts"`
	ChargeArrivals int32  `json:"charge_arrivals"`
	Order          string `json:"order"`
}

func cancelOrder(t *testing.T, target int32, phase string) cancellationResult {
	t.Helper()
	parent, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	var sent, received, completed, interrupted, chargeClient, chargeServer atomic.Int32
	stopped := make(chan struct{})
	client := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		switch method {
		case pb.CurrencyService_Convert_FullMethodName:
			if sent.Add(1) == target && phase == "before_send" {
				cancel()
			}
		case pb.PaymentService_Charge_FullMethodName:
			chargeClient.Add(1)
		}
		return invoke(ctx, method, req, reply, cc, opts...)
	}
	server := func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handle grpc.UnaryHandler) (any, error) {
		switch info.FullMethod {
		case pb.CurrencyService_Convert_FullMethodName:
			if received.Add(1) == target {
				defer close(stopped)
				if phase == "in_flight" {
					// Cancel only the parent checkout, never the dependency's context.
					cancel()
					timer := time.NewTimer(150 * time.Millisecond)
					defer timer.Stop()
					select {
					case <-ctx.Done():
						if ctx.Err() != context.Canceled {
							return nil, fmt.Errorf("unexpected dependency timeout")
						}
						interrupted.Add(1)
						return nil, status.Error(codes.Canceled, "caller cancelled")
					case <-timer.C:
						if ctx.Err() != nil {
							return nil, fmt.Errorf("ambiguous cancellation boundary")
						}
					}
				}
				response, err := handle(ctx, req)
				if err == nil {
					completed.Add(1)
				}
				return response, err
			}
		case pb.PaymentService_Charge_FullMethodName:
			chargeServer.Add(1)
		}
		return handle(ctx, req)
	}
	svc := contextCheckout(t, server, client)
	reply, err := svc.PlaceOrder(parent, sameOrder())
	// The caller can finish before the server has observed the cancellation.
	if phase == "in_flight" {
		select {
		case <-stopped:
		case <-time.After(3 * time.Second):
			t.Fatal("target receiver did not finish")
		}
	}
	if phase == "control" {
		if !validOrder(reply, err) || parent.Err() != nil {
			t.Fatal("control order failed")
		}
	} else if err == nil || reply != nil || parent.Err() != context.Canceled {
		t.Fatal("invalid cancellation")
	}
	if sent.Load() < target || received.Load() > 2 {
		t.Fatal("unexpected conversion count")
	}
	name := map[int32]string{1: "item", 2: "shipping"}[target]
	var reached int32
	if received.Load() >= target {
		reached = 1
	}
	return cancellationResult{name, phase, reached, completed.Load(), interrupted.Load(), chargeClient.Load(), chargeServer.Load(), status.Code(err).String()}
}

func TestOrderCancellation(t *testing.T) {
	var rows []cancellationResult
	for repeat := 0; repeat < 4; repeat++ {
		for _, target := range []int32{1, 2} {
			for _, phase := range []string{"control", "before_send", "in_flight"} {
				label := fmt.Sprintf("%d_%d_%s", repeat, target, phase)
				if !t.Run(label, func(t *testing.T) { rows = append(rows, cancelOrder(t, target, phase)) }) {
					t.Fatal("unverified cancellation case")
				}
			}
		}
	}
	raw, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("could not serialize trial")
	}
	fmt.Println("ORDER_CANCEL", string(raw))
}
