package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/test/bufconn"
)

type timingPayment struct {
	pb.UnimplementedPaymentServiceServer
	seen chan metadata.MD
}

func (p *timingPayment) Charge(ctx context.Context, _ *pb.ChargeRequest) (*pb.ChargeResponse, error) {
	md, _ := metadata.FromIncomingContext(ctx)
	p.seen <- md
	if ids := md.Get("x-lab-charge-id"); len(ids) == 1 {
		err := grpc.SetTrailer(ctx, metadata.Pairs("x-lab-charge-offsets", ids[0]+":2:7:8"))
		if err != nil {
			return nil, err
		}
	}
	return &pb.ChargeResponse{TransactionId: "stub"}, nil
}

func timingRow(t *testing.T, path, id, middle string, count int) [3]int64 {
	t.Helper()
	b, err := os.ReadFile(path)
	rows := bytes.Split(bytes.TrimSpace(b), []byte("\n"))
	if err != nil || len(rows) != count {
		t.Fatal("wrong number of recorded charges")
	}
	var data map[string]json.RawMessage
	if json.Unmarshal(rows[count-1], &data) != nil || len(data) != 5 || string(data["id"]) != strconv.Quote(id) {
		t.Fatal("unpaired timing id or extra fields")
	}
	var us [4]int64
	for i, k := range []string{"before_us", middle, "after_us", "total_us"} {
		us[i], err = strconv.ParseInt(string(data[k]), 10, 64)
		if err != nil || us[i] < 0 {
			t.Fatal("expected nonnegative integer microseconds")
		}
	}
	if us[0]+us[1]+us[2] != us[3] {
		t.Fatal("segment sum differs from total")
	}
	return [3]int64{us[0], us[1], us[2]}
}

func TestChargeTimingClient(t *testing.T) {
	// Exercise gRPC metadata and trailer handling entirely in memory.
	listener := bufconn.Listen(65536)
	srv := grpc.NewServer()
	seen := make(chan metadata.MD, 1)
	pb.RegisterPaymentServiceServer(srv, &timingPayment{seen: seen})
	go srv.Serve(listener)
	defer srv.Stop()
	conn, err := grpc.NewClient("passthrough:///buffer", grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	const addr = "127.0.0.1:10001"
	cs := checkoutService{paymentSvcConn: conn, paymentSvcAddr: addr, cartSvcAddr: addr}
	dir := t.TempDir()
	control := filepath.Join(dir, "control")
	t.Setenv("BOUTIQUE_PROBE_CONTROL", control)
	probe := "b05e0001-timing-test"
	ids := map[string]bool{}
	validID := regexp.MustCompile("^[0-9a-f]{32}$")
	for _, tc := range []struct {
		user, dir, mode, forward string
		offsetSeconds            int64
	}{
		{"ordinary", dir, "T01", "", 0}, {probe, "", "T02", "", 0},
		{"ordinary", dir, "P23", "", 0}, {probe, "", "P12", "", 0}, {probe, dir, "T00", "", 0},
		{probe, dir, "", "", 0}, {probe, dir, "T01", "", 0}, {probe, dir, "T04", "", 0},
		{probe, dir, "T02", "T02", 0}, {probe, dir, "T03", "T03", 0},
		{probe, dir, "T05", "T05", 0}, {probe, dir, "T06", "T06", 0},
		{probe, dir, "T05", "", -60}, {probe, dir, "T06", "", -61},
		{probe, dir, "T06", "", 120}, {probe, dir, "T07", "", 0},
		{probe, dir, "T05,T06", "", 0}, {probe, dir, "200", "", 0},
		{probe, dir, "L01", "", 0}, {probe, dir, "L02", "L02", 0}, {probe, dir, "L03", "L03", 0},
		{probe, dir, "L04", "", 0}, {probe, dir, "L05", "L05", 0}, {probe, dir, "L06", "L06", 0},
		{"ordinary", dir, "L02", "", 0}, {probe, "", "L03", "", 0},
		{probe, dir, "L01", "", -60}, {probe, dir, "L06", "", -61}, {probe, dir, "L05", "", 120},
		{probe, dir, "L00", "", 0}, {probe, dir, "L07", "", 0}, {probe, dir, "L23", "", 0},
		{probe, dir, "L03,L06", "", 0}, {probe, dir, "L1", "", 0}, {probe, dir, "400", "", 0},
		{probe, dir, "P12", "T02", 0}, {probe, dir, "P13", "T03", 0}, {probe, dir, "P14", "", 0},
		{probe, dir, "P15", "T05", 0}, {probe, dir, "P16", "T06", 0},
		{probe, dir, "P23", "P23", 0}, {probe, dir, "P24", "T02", 0},
		{probe, dir, "P25", "P25", 0}, {probe, dir, "P26", "P26", 0},
		{probe, dir, "P34", "T03", 0}, {probe, dir, "P35", "P35", 0}, {probe, dir, "P36", "P36", 0},
		{probe, dir, "P45", "T05", 0}, {probe, dir, "P46", "T06", 0}, {probe, dir, "P56", "P56", 0},
		{probe, dir, "P12", "", -60}, {probe, dir, "P14", "", -61}, {probe, dir, "P56", "", 120},
		{probe, dir, "P11", "", 0}, {probe, dir, "P44", "", 0}, {probe, dir, "P32", "", 0},
		{probe, dir, "P41", "", 0}, {probe, dir, "P01", "", 0}, {probe, dir, "P17", "", 0},
		{probe, dir, "P123", "", 0}, {probe, dir, "P12,P34", "", 0}, {probe, dir, "p12", "", 0},
	} {
		t.Setenv("BOUTIQUE_TIMING_DIR", tc.dir)
		var data []byte
		if tc.mode != "" {
			data = []byte(fmt.Sprintf("%s %d", tc.mode, time.Now().Unix()+tc.offsetSeconds))
		}
		if err := os.WriteFile(control, data, 0600); err != nil {
			t.Fatal(err)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		resp, err := cs.measuredCharge(ctx, tc.user, &pb.ChargeRequest{})
		cancel()
		if err != nil || resp.GetTransactionId() != "stub" {
			t.Fatal("Charge failed", err)
		}
		md := <-seen
		keys, phase := md.Get("x-lab-charge-id"), md.Get("x-lab-charge-phase")
		if tc.forward == "" && len(phase) != 0 || tc.forward != "" && (len(phase) != 1 || phase[0] != tc.forward) {
			t.Fatalf("mode %q sent phase %v, want %q", tc.mode, phase, tc.forward)
		}
		if tc.user != probe || tc.dir == "" {
			if len(keys) != 0 {
				t.Fatal("unexpected timing metadata")
			}
			continue
		}
		if len(keys) != 1 || !validID.MatchString(keys[0]) || ids[keys[0]] {
			t.Fatal("missing, invalid or reused id")
		}
		id := keys[0]
		ids[id] = true
		server := timingRow(t, filepath.Join(dir, "server.jsonl"), id, "handler_us", len(ids))
		if server != [3]int64{2, 5, 1} {
			t.Fatal("server offsets must be differenced locally")
		}
		client := timingRow(t, filepath.Join(dir, "client.jsonl"), id, "rpc_us", len(ids))
		var before, after int64
		if tc.offsetSeconds == 0 {
			switch tc.mode {
			case "T01", "P12", "P13", "P15", "P16":
				before = 1
			case "T04", "P24", "P34", "P45", "P46":
				after = 1
			case "L01":
				before = 2
			case "L04":
				after = 2
			case "P14":
				before, after = 1, 1
			}
		}
		// Allow timer granularity when distinguishing zero, one and two waits.
		if client[0]/190000 != before || client[2]/190000 != after {
			t.Fatalf("unexpected client wait for %q (offset %d): %v", tc.mode, tc.offsetSeconds, client)
		}
	}
	for _, key := range []string{"x-lab-charge-id", "x-lab-charge-phase"} {
		ctx := metadata.AppendToOutgoingContext(context.Background(), key, "P23")
		if _, err := cs.measuredCharge(ctx, probe, &pb.ChargeRequest{}); err == nil || len(seen) != 0 {
			t.Fatal("preloaded timing metadata reached the payment stub")
		}
	}
	for _, target := range []string{"127.0.0.1:10002", "192.0.2.1:10001"} {
		cs.paymentSvcAddr = target
		if target == "192.0.2.1:10001" {
			cs.cartSvcAddr = target
		}
		if _, err := cs.measuredCharge(context.Background(), probe, &pb.ChargeRequest{}); err == nil || len(seen) != 0 {
			t.Fatal("non-isolated target reached the payment stub")
		}
	}
}

func TestChargeTimingRejectBadTrailer(t *testing.T) {
	for _, bad := range [][]string{
		nil, {"id:0:1:2", "id:0:1:2"}, {"other:0:1:2"}, {"id:2:1:3"}, {"id:-1:1:3"},
		{"id:0:abc:2"}, {"id:1:2"}, {"id:1:2:3:4"},
	} {
		if _, ok := serverOffsets("id", bad); ok {
			t.Fatal("accepted malformed or unpaired trailer")
		}
	}
}
