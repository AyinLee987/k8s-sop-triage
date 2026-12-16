// Only installed in the loopback checkoutservice by timing_overlay.install.
package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/netip"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/metadata"
)

var timingMu sync.Mutex

// Counts are 200 ms waits in a single Charge. The L controls put the
// same two waits as a P control in one position.
// Never forward client-only positions or a list of phases to the fixture.
func chargePhases(mode string) (before, after int, server string) {
	switch mode {
	case "T01":
		return 1, 0, ""
	case "T04":
		return 0, 1, ""
	case "L01":
		return 2, 0, ""
	case "L04":
		return 0, 2, ""
	case "P14":
		return 1, 1, ""
	case "P12", "P13", "P15", "P16":
		return 1, 0, "T0" + mode[2:]
	case "P24", "P34":
		return 0, 1, "T0" + mode[1:2]
	case "P45", "P46":
		return 0, 1, "T0" + mode[2:]
	case "T02", "T03", "T05", "T06", "P23", "P25", "P26", "P35", "P36", "P56", "L02", "L03", "L05", "L06":
		return 0, 0, mode
	default:
		return 0, 0, ""
	}
}

func (cs *checkoutService) measuredCharge(ctx context.Context, user string, req *pb.ChargeRequest) (*pb.ChargeResponse, error) {
	md, _ := metadata.FromOutgoingContext(ctx)
	if len(md.Get("x-lab-charge-id")) != 0 || len(md.Get("x-lab-charge-phase")) != 0 {
		return nil, errors.New("reserved charge timing metadata")
	}
	payment := pb.NewPaymentServiceClient(cs.paymentSvcConn)
	dir := os.Getenv("BOUTIQUE_TIMING_DIR")
	if dir == "" || !strings.HasPrefix(user, "b05e0001-") {
		return payment.Charge(ctx, req)
	}
	// The local runtime sends all dependencies to the same disposable fixture.
	addr, err := netip.ParseAddrPort(cs.paymentSvcAddr)
	if err != nil || !addr.Addr().IsLoopback() || addr.Port() == 0 || cs.paymentSvcAddr != cs.cartSvcAddr || !filepath.IsAbs(dir) {
		return nil, errors.New("timing requires the isolated local fixture")
	}
	var raw [16]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return nil, errors.New("could not generate measurement id")
	}
	id := hex.EncodeToString(raw[:])
	before, after, phase := chargePhases(probeCase(user))
	ctx = metadata.AppendToOutgoingContext(ctx, "x-lab-charge-id", id)
	if phase != "" {
		ctx = metadata.AppendToOutgoingContext(ctx, "x-lab-charge-phase", phase)
	}
	var trailer metadata.MD
	start := time.Now()
	for range before {
		time.Sleep(200 * time.Millisecond)
	}
	sent := time.Now()
	resp, err := payment.Charge(ctx, req, grpc.Trailer(&trailer))
	received := time.Now()
	for range after {
		time.Sleep(200 * time.Millisecond)
	}
	end := time.Now()
	if err != nil {
		return resp, err
	}

	// Round cumulative offsets, then difference. Segment sums equal the total.
	client := [3]int64{sent.Sub(start).Microseconds(), received.Sub(start).Microseconds(), end.Sub(start).Microseconds()}
	server, ok := serverOffsets(id, trailer.Get("x-lab-charge-offsets"))
	if !ok {
		return nil, errors.New("missing or invalid charge timing trailer")
	}
	timingMu.Lock()
	defer timingMu.Unlock()
	if writeTiming(filepath.Join(dir, "server.jsonl"), id, "handler_us", server) != nil ||
		writeTiming(filepath.Join(dir, "client.jsonl"), id, "rpc_us", client) != nil {
		return nil, errors.New("failed to persist charge measurements")
	}
	return resp, nil
}

func serverOffsets(id string, values []string) ([3]int64, bool) {
	var us [3]int64
	if len(values) != 1 {
		return us, false
	}
	fields := strings.Split(values[0], ":")
	if len(fields) != 4 || fields[0] != id {
		return us, false
	}
	var previous int64
	for i := range us {
		n, err := strconv.ParseInt(fields[i+1], 10, 64)
		if err != nil || n < previous {
			return us, false
		}
		us[i], previous = n, n
	}
	return us, true
}

func writeTiming(path, id, middle string, us [3]int64) error {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	err = json.NewEncoder(f).Encode(map[string]any{
		"id": id, "before_us": us[0], middle: us[1] - us[0], "after_us": us[2] - us[1], "total_us": us[2],
	})
	closeErr := f.Close()
	if err != nil {
		return err
	}
	return closeErr
}
