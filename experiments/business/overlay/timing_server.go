// Local payment fixture only. The trailer carries an opaque ID and local offsets.
package main

import (
	"context"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/peer"
	"google.golang.org/grpc/status"
)

var chargeID = regexp.MustCompile("^[0-9a-f]{32}$")

func delayCharge() {
	time.Sleep(200 * time.Millisecond)
}

func (f *fixtures) Charge(ctx context.Context, req *pb.ChargeRequest) (*pb.ChargeResponse, error) {
	start := time.Now()
	md, _ := metadata.FromIncomingContext(ctx)
	ids, phases := md.Get("x-lab-charge-id"), md.Get("x-lab-charge-phase")
	if len(ids) == 0 && len(phases) == 0 {
		return f.chargeCore(ctx, req, 0)
	}
	p, ok := peer.FromContext(ctx)
	if !ok || f.amounts || !filepath.IsAbs(os.Getenv("BOUTIQUE_TIMING_DIR")) {
		return nil, status.Error(codes.FailedPrecondition, "charge timing disabled")
	}
	addr, ok := p.Addr.(*net.TCPAddr)
	if !ok || !addr.IP.IsLoopback() || len(ids) != 1 || !chargeID.MatchString(ids[0]) || len(phases) > 1 {
		return nil, status.Error(codes.InvalidArgument, "invalid timing metadata")
	}
	var phase string
	if len(phases) == 1 {
		switch phases[0] {
		case "T02", "T03", "T05", "T06", "P23", "P25", "P26", "P35", "P36", "P56", "L02", "L03", "L05", "L06":
			phase = phases[0]
		default:
			return nil, status.Error(codes.InvalidArgument, "invalid timing phase")
		}
	}
	// The allowlist above gives each requested position exactly one digit.
	waits := func(position string) int {
		if !strings.Contains(phase, position) {
			return 0
		}
		if strings.HasPrefix(phase, "L") {
			return 2
		}
		return 1
	}
	for range waits("2") {
		delayCharge()
	}
	entered := time.Now()
	resp, err := f.chargeCore(ctx, req, waits("3"))
	returned := time.Now()
	if err != nil {
		return resp, err
	}
	for range waits("5") {
		delayCharge()
	}
	end := time.Now()
	for range waits("6") {
		// The client is still inside Charge, but server timing has ended.
		// This is deliberately local work in the unmeasured RPC interval.
		delayCharge()
	}
	// Return cumulative local offsets. The original fixture event stays in
	// chargeCore, while both extra files are written after the client timer.
	value := fmt.Sprintf("%s:%d:%d:%d", ids[0], entered.Sub(start).Microseconds(),
		returned.Sub(start).Microseconds(), end.Sub(start).Microseconds())
	if err := grpc.SetTrailer(ctx, metadata.Pairs("x-lab-charge-offsets", value)); err != nil {
		return nil, status.Error(codes.Internal, "charge timing trailer unavailable")
	}
	return resp, nil
}
