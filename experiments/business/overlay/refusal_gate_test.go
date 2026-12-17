// In-memory RPCs only. No listener, real credentials or external payment path.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/peer"
	"google.golang.org/grpc/status"
)

func gateFixture(t *testing.T, mode string, age time.Duration) (*fixtures, *bytes.Buffer, *bytes.Buffer) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "probe.control")
	if err := os.WriteFile(path, []byte(fmt.Sprintf("%s %d", mode, time.Now().Add(-age).Unix())), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("BOUTIQUE_PROBE_CONTROL", path)
	var events, timings bytes.Buffer
	gate.log = json.NewEncoder(&timings)
	t.Cleanup(func() {
		gate.log, gate.used, gate.wave = nil, nil, nil
	})
	return &fixtures{events: json.NewEncoder(&events), sessions: map[string]int{}}, &events, &timings
}

func gateContext(users ...string) context.Context {
	ctx := peer.NewContext(context.Background(), &peer.Peer{Addr: &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)}})
	return metadata.NewIncomingContext(ctx, metadata.MD{"x-lab-post-order": users})
}

const sampleCohort = "0123456789ab"

func gateUser(role string) string {
	return "b05e0001-" + role + "-4abc-8def-" + sampleCohort
}

func invokeGate(ctx context.Context, f *fixtures, calls *int32) (any, error) {
	info := &grpc.UnaryServerInfo{FullMethod: pb.PaymentService_Charge_FullMethodName}
	return f.refusalGate(ctx, &pb.ChargeRequest{}, info, func(context.Context, any) (any, error) {
		atomic.AddInt32(calls, 1)
		return "simulated", nil
	})
}

func TestRefusalGateWaves(t *testing.T) {
	for _, mode := range []string{
		"G000", "G001", "G010", "G011", "G100", "G101", "G110", "G111",
		"H000", "H001", "H010", "H011", "H100", "H101", "H110", "H111",
	} {
		t.Run(mode, func(t *testing.T) {
			f, events, timings := gateFixture(t, mode, 0)
			type result struct {
				role string
				resp any
				err  error
			}
			results := make(chan result, 4)
			var calls int32
			for _, role := range []string{"b003", "b002", "b001", "a001"} {
				go func(role string) {
					resp, err := invokeGate(gateContext(gateUser(role)), f, &calls)
					results <- result{role, resp, err}
				}(role)
			}
			for i := 0; i < 4; i++ {
				r := <-results
				if r.role == "a001" {
					if r.resp != nil || status.Code(r.err) != codes.Code(400) || status.Convert(r.err).Message() != rejection {
						t.Fatal("lost the simulated refusal")
					}
				} else if r.err != nil || r.resp != "simulated" {
					t.Fatal("ordinary payment did not reach the original handler")
				}
			}
			if calls != 3 || len(f.sessions) != 4 || bytes.Count(events.Bytes(), []byte("paymentservice.Charge")) != 4 {
				t.Fatal("unexpected charge count")
			}
			if strings.Contains(events.String()+timings.String(), "b05e0001-") {
				t.Fatal("session value leaked")
			}
			observed := make(map[string]bool)
			for _, line := range bytes.Split(bytes.TrimSpace(timings.Bytes()), []byte("\n")) {
				var row gateObservation
				var fields map[string]any
				if json.Unmarshal(line, &row) != nil || json.Unmarshal(line, &fields) != nil || len(fields) != 7 || row.Mode != mode ||
					observed[row.Role] || row.Cohort != sampleCohort || row.Barrier < 0 ||
					row.Slot < 0 || row.Own < 0 || row.Total < row.Slot || row.Total < row.Own {
					t.Fatal("invalid timing record")
				}
				observed[row.Role] = true
				slow := mode[2] == '1'
				// H100 stays blocked with both request delays off. H010
				// recovers with a slow rejection but no background holder.
				shared := mode[1] == '1' && (mode[0] == 'H' || slow)
				own := mode[3] == '1'
				if row.Role == "a001" {
					if row.Slot != 0 || row.Own != 0 || (row.Total > 190000) != slow {
						t.Fatal("misplaced refusal delay")
					}
				} else {
					if (row.Slot > 190000) != shared || (row.Own > 190000) != own ||
						(row.Total > 190000) != (shared || own) || (!own && row.Own != 0) {
						t.Fatal("shared queue and independent wait must be distinguishable")
					}
					if shared && own && row.Total+100000 >= row.Slot+row.Own {
						t.Fatal("independent waits were serialized")
					}
				}
			}
			if len(observed) != 4 || !observed["a001"] || !observed["b001"] || !observed["b002"] || !observed["b003"] {
				t.Fatal("missing or unexpected cohort member")
			}
			if _, err := invokeGate(gateContext(gateUser("a001")), f, &calls); status.Code(err) != codes.FailedPrecondition {
				t.Fatal("replayed cohort accepted")
			}
		})
	}
}

func TestRefusalGateBypass(t *testing.T) {
	user := gateUser("a001")
	for _, tc := range []struct {
		mode string
		age  time.Duration
		md   []string
	}{
		{"G110", time.Minute, []string{user}},
		{"H110", time.Minute, []string{user}},
		{"H112", 0, []string{user}},
		{"X110", 0, []string{user}},
		{"G112", 0, []string{user}},
		{"H111+999", 0, []string{user}},
		{"G111+120", time.Minute, []string{user}},
		{"G110", 0, nil},
		{"G110", 0, []string{gateUser("c001")}},
		{"G110", 0, []string{user + "0"}},
		{"G110", 0, []string{user, user}},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			f, events, timings := gateFixture(t, tc.mode, tc.age)
			var calls int32
			resp, err := invokeGate(gateContext(tc.md...), f, &calls)
			if resp != "simulated" || err != nil || calls != 1 || timings.Len() != 0 || events.Len() == 0 {
				t.Fatal("missing, malformed or stale control must bypass the gate")
			}
		})
	}
}

func TestBackgroundHolderIndependentOfRefusedHandler(t *testing.T) {
	for _, abort := range []bool{false, true} {
		var g refusalCoordinator
		var w *refusalWave
		for _, role := range []string{"a001", "b001", "b002", "b003"} {
			var err error
			w, err = g.join("H100", role, sampleCohort)
			if err != nil {
				t.Fatal(err)
			}
		}
		// The refused handler never runs. Waiting for it to release the
		// permit would time out, and failing to reserve it would skip the wait.
		if !abort {
			ctx, cancel := context.WithDeadline(context.Background(), w.deadline)
			row := gateObservation{Role: "b001"}
			err := w.wait(ctx, w.start, &row)
			cancel()
			if err != nil || row.Slot < 190000 || row.Own != 0 {
				t.Fatalf("unexpected independent wait: %+v %v", row, err)
			}
		}
		for i := 0; i < 4; i++ {
			g.leave(w, !abort)
		}
		select {
		case <-w.holderDone:
		default:
			t.Fatal("background task survived the wave")
		}
		if g.wave != nil || len(w.slot) != 0 || w.interrupted() != abort {
			t.Fatal("incorrect wave cleanup")
		}
	}
}

func TestRefusalGateAborts(t *testing.T) {
	for _, tc := range []struct{ mode, role, cohort string }{
		{"G010", "a001", sampleCohort},
		{"G110", "b001", sampleCohort},
		{"G010", "b001", "abcdef012345"},
	} {
		var g refusalCoordinator
		w, err := g.join("G010", "a001", sampleCohort)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := g.join(tc.mode, tc.role, tc.cohort); err == nil || !w.interrupted() {
			t.Fatal("mixed or duplicate arrival did not abort the cohort")
		}
		g.leave(w, false)
	}
	f, _, timings := gateFixture(t, "G110", 0)
	var calls int32
	ctx, cancel := context.WithTimeout(gateContext(gateUser("b001")), 40*time.Millisecond)
	defer cancel()
	_, err := invokeGate(ctx, f, &calls)
	if status.Code(err) != codes.DeadlineExceeded || calls != 0 || timings.Len() != 0 || gate.wave != nil {
		t.Fatal("missing participants escaped the barrier or left a live wave")
	}
}

func TestExtraDelayOnlyFollowsOneSuccessfulRequest(t *testing.T) {
	for _, tc := range []struct {
		mode string
		min  time.Duration
	}{{"G000+0", 0}, {"G000+120", 120 * time.Millisecond}, {"H000+240", 240 * time.Millisecond}} {
		if !gateMode.MatchString(tc.mode) {
			t.Fatal("invalid mode")
		}
		var g refusalCoordinator
		var w *refusalWave
		for _, role := range []string{"a001", "b001", "b002", "b003"} {
			var err error
			w, err = g.join(tc.mode, role, sampleCohort)
			if err != nil {
				t.Fatal(err)
			}
		}
		for _, role := range []string{"a001", "b001", "b002", "b003"} {
			row := gateObservation{Role: role}
			started := time.Now()
			if err := w.wait(context.Background(), started, &row); err != nil {
				t.Fatal(err)
			}
			elapsed := time.Since(started)
			if row.Own != 0 || row.Slot > 80000 || len(w.slot) != 0 {
				t.Fatal("unexpected hold during independent work")
			}
			if role == "b003" && elapsed < tc.min || (role != "b003" || tc.min == 0) && elapsed > 80*time.Millisecond {
				t.Fatal("misplaced extra delay")
			}
			g.leave(w, true)
		}
	}
}
