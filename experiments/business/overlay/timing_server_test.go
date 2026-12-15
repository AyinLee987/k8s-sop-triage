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
		{"disabled", handler, local, "", false},
		{"remote", handler, "192.0.2.1", dir, false},
		{"amounts", handler, local, dir, false},
		{"no-id", metadata.Pairs(phase, "T03"), local, dir, false},
		{"bad-id", metadata.Pairs(key, "not-hex"), local, dir, false},
		{"two-ids", metadata.Join(valid, valid), local, dir, false},
		{"two-phases", metadata.Pairs(key, id, phase, "T02", phase, "T03"), local, dir, false},
		{"client-only", metadata.Pairs(key, id, phase, "T04"), local, dir, false},
		{"empty-phase", metadata.Pairs(key, id, phase, ""), local, dir, false},
		{"unknown-phase", metadata.Pairs(key, id, phase, "T07"), local, dir, false},
		{"phase-list", metadata.Pairs(key, id, phase, "T05,T06"), local, dir, false},
		{"duration", metadata.Pairs(key, id, phase, "200"), local, dir, false},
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
				injected := (tc.name == "before" && i == 0) || (tc.name == "handler" && i == 1) || (tc.name == "after" && i == 2)
				if injected && n-prev < 190000 {
					t.Fatal("fixed wait missing from its intended segment")
				}
				prev = n
			}
			// Compare only clocks from this process. The extra wait must have
			// happened before SetTrailer but outside the entire reported span.
			if tc.name == "residual" && stream.trailerAt.Sub(start).Microseconds()-prev < 190000 {
				t.Fatal("missing unmeasured wait before response trailer")
			}
		})
	}
}
