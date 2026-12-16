package main

import (
	"bytes"
	"context"
	"encoding/json"
	"net"
	"strconv"
	"strings"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/peer"
)

// Capture the real handler's response trailer without opening a socket.
type timingTransport struct {
	grpc.ServerTransportStream
	trailer   metadata.MD
	trailerAt time.Time
}

func (s *timingTransport) SetTrailer(md metadata.MD) error {
	s.trailerAt = time.Now()
	s.trailer = metadata.Join(s.trailer, md)
	return nil
}

func TestChargeTimingServer(t *testing.T) {
	const id = "00112233445566778899aabbccddeeff"
	const key = "x-lab-charge-id"
	const phase = "x-lab-charge-phase"
	local := "127.0.0.1"
	dir := t.TempDir()
	valid := metadata.Pairs(key, id)
	before := metadata.Pairs(key, id, phase, "T02")
	handler := metadata.Pairs(key, id, phase, "T03")
	// Expected counts of 200 ms waits in order: before, handler, after, residual.
	waits := map[string][4]int64{
		"before": {0: 1}, "handler": {1: 1}, "after": {2: 1}, "residual": {3: 1},
		"L02": {0: 2}, "L03": {1: 2}, "L05": {2: 2}, "L06": {3: 2},
		"P23": {0: 1, 1: 1}, "P25": {0: 1, 2: 1}, "P26": {0: 1, 3: 1},
		"P35": {1: 1, 2: 1}, "P36": {1: 1, 3: 1}, "P56": {2: 1, 3: 1},
	}
	for _, tc := range []struct {
		name    string
		md      metadata.MD
		ip, dir string
		allow   bool
	}{
		{"plain", nil, local, "", true},
		{"control", valid, local, dir, true},
		{"before", before, local, dir, true},
		{"handler", handler, local, dir, true},
		{"after", metadata.Pairs(key, id, phase, "T05"), local, dir, true},
		{"residual", metadata.Pairs(key, id, phase, "T06"), local, dir, true},
		{"L02", metadata.Pairs(key, id, phase, "L02"), local, dir, true},
		{"L03", metadata.Pairs(key, id, phase, "L03"), local, dir, true},
		{"L05", metadata.Pairs(key, id, phase, "L05"), local, dir, true},
		{"L06", metadata.Pairs(key, id, phase, "L06"), local, dir, true},
		{"P23", metadata.Pairs(key, id, phase, "P23"), local, dir, true},
		{"P25", metadata.Pairs(key, id, phase, "P25"), local, dir, true},
		{"P26", metadata.Pairs(key, id, phase, "P26"), local, dir, true},
		{"P35", metadata.Pairs(key, id, phase, "P35"), local, dir, true},
		{"P36", metadata.Pairs(key, id, phase, "P36"), local, dir, true},
		{"P56", metadata.Pairs(key, id, phase, "P56"), local, dir, true},
		{"disabled", handler, local, "", false},
		{"disabled-pair", metadata.Pairs(key, id, phase, "P23"), local, "", false},
		{"remote-pair", metadata.Pairs(key, id, phase, "P56"), "192.0.2.1", dir, false},
		{"remote", handler, "192.0.2.1", dir, false},
		{"amounts", handler, local, dir, false},
		{"no-id", metadata.Pairs(phase, "T03"), local, dir, false},
		{"bad-id", metadata.Pairs(key, "not-hex"), local, dir, false},
		{"two-ids", metadata.Join(valid, valid), local, dir, false},
		{"two-phases", metadata.Pairs(key, id, phase, "T02", phase, "T03"), local, dir, false},
		{"duplicate-pair", metadata.Pairs(key, id, phase, "P23", phase, "P23"), local, dir, false},
		{"pair-list", metadata.Pairs(key, id, phase, "P23,P56"), local, dir, false},
		{"duplicate-position", metadata.Pairs(key, id, phase, "P22"), local, dir, false},
		{"reversed-pair", metadata.Pairs(key, id, phase, "P32"), local, dir, false},
		{"too-many", metadata.Pairs(key, id, phase, "P235"), local, dir, false},
		{"client-pair", metadata.Pairs(key, id, phase, "P14"), local, dir, false},
		{"mixed-pair", metadata.Pairs(key, id, phase, "P12"), local, dir, false},
		{"client-only", metadata.Pairs(key, id, phase, "T04"), local, dir, false},
		{"empty-phase", metadata.Pairs(key, id, phase, ""), local, dir, false},
		{"unknown-phase", metadata.Pairs(key, id, phase, "T07"), local, dir, false},
		{"phase-list", metadata.Pairs(key, id, phase, "T05,T06"), local, dir, false},
		{"duration", metadata.Pairs(key, id, phase, "200"), local, dir, false},
		{"double-duration", metadata.Pairs(key, id, phase, "400"), local, dir, false},
		{"long-client-before", metadata.Pairs(key, id, phase, "L01"), local, dir, false},
		{"long-client-after", metadata.Pairs(key, id, phase, "L04"), local, dir, false},
		{"long-pair", metadata.Pairs(key, id, phase, "L23"), local, dir, false},
		{"long-list", metadata.Pairs(key, id, phase, "L03,L06"), local, dir, false},
		{"long-duplicate", metadata.Pairs(key, id, phase, "L05", phase, "L05"), local, dir, false},
		{"long-mixed", metadata.Pairs(key, id, phase, "L02", phase, "T05"), local, dir, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("BOUTIQUE_TIMING_DIR", tc.dir)
			stream := &timingTransport{}
			ctx := grpc.NewContextWithServerTransportStream(context.Background(), stream)
			ctx = metadata.NewIncomingContext(ctx, tc.md)
			ctx = peer.NewContext(ctx, &peer.Peer{Addr: &net.TCPAddr{IP: net.ParseIP(tc.ip)}})
			var events bytes.Buffer
			f := fixtures{events: json.NewEncoder(&events), amounts: tc.name == "amounts"}
			start := time.Now()
			resp, err := f.Charge(ctx, &pb.ChargeRequest{})
			if !tc.allow {
				if err == nil || events.Len() != 0 || len(stream.trailer) != 0 {
					t.Fatal("invalid timing request reached the payment fixture")
				}
				return
			}
			var event map[string]string
			if err != nil || resp.GetTransactionId() != "demo-charge" || json.Unmarshal(events.Bytes(), &event) != nil ||
				event["method"] != "paymentservice.Charge" || event["status"] != "OK" {
				t.Fatal("expected the original payment result and exactly one payment event")
			}
			if tc.md == nil {
				if len(stream.trailer) != 0 {
					t.Fatal("ordinary payment sent timing data")
				}
				return
			}
			values := stream.trailer.Get("x-lab-charge-offsets")
			if len(values) != 1 {
				t.Fatal("expected one timing trailer")
			}
			fields := strings.Split(values[0], ":")
			if len(fields) != 4 || fields[0] != id {
				t.Fatal("timing trailer lost its id or offsets")
			}
			var prev int64
			for i, field := range fields[1:] {
				n, err := strconv.ParseInt(field, 10, 64)
				if err != nil || n < prev {
					t.Fatal("expected nondecreasing offsets")
				}
				if (n-prev)/190000 != waits[tc.name][i] {
					t.Fatalf("unexpected wait in segment %d (%d us)", i, n-prev)
				}
				prev = n
			}
			// Compare only clocks from this process. The extra wait must have
			// happened before SetTrailer but outside the entire reported span.
			residual := stream.trailerAt.Sub(start).Microseconds() - prev
			if residual/190000 != waits[tc.name][3] {
				t.Fatalf("unexpected unmeasured wait before response trailer (%d us)", residual)
			}
		})
	}
}
