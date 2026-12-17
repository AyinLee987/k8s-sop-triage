// Compiled only into the disposable, loopback-only payment fixture.
package main

import (
	"context"
	"encoding/json"
	"net"
	"os"
	"regexp"
	"sync"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/peer"
	"google.golang.org/grpc/status"
)

const (
	gateTimeout = 3 * time.Second
	gateDelay   = 240 * time.Millisecond
	rejection   = "Sorry, we cannot process visa_electron credit cards. Only VISA or MasterCard is accepted."
)

var (
	gateSession = regexp.MustCompile("^b05e0001-(a001|b00[123])-[0-9a-f]{4}-[0-9a-f]{4}-([0-9a-f]{12})$")
	gateMode    = regexp.MustCompile(`^[GH][01]{3}(\+(0|120|240))?$`)
	gateFailed  = status.Error(codes.FailedPrecondition, "invalid or interrupted synthetic cohort")
	gate        refusalCoordinator
)

type gateObservation struct {
	Mode    string `json:"mode"`
	Role    string `json:"role"`
	Cohort  string `json:"cohort"`
	Barrier int64  `json:"barrier_us"`
	Slot    int64  `json:"slot_us"`
	Own     int64  `json:"own_us"`
	Total   int64  `json:"total_us"`
}

type refusalWave struct {
	mode, cohort string
	roles        map[string]bool
	active       int
	deadline     time.Time
	start        time.Time
	ready        chan struct{}
	failed       chan struct{}
	slot         chan struct{}
	holderDone   chan struct{}
}

// One fixture process serves one experiment. Retain only the short, random
// cohort codes to reject replays after a wave has finished or timed out.
type refusalCoordinator struct {
	mu   sync.Mutex
	wave *refusalWave
	used map[string]bool
	log  *json.Encoder
}

func (g *refusalCoordinator) join(mode, role, cohort string) (*refusalWave, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.wave == nil {
		if g.used[cohort] {
			return nil, gateFailed
		}
		if g.used == nil {
			g.used = make(map[string]bool)
		}
		g.used[cohort] = true
		g.wave = &refusalWave{
			mode: mode, cohort: cohort, roles: make(map[string]bool),
			deadline: time.Now().Add(gateTimeout),
			ready:    make(chan struct{}), failed: make(chan struct{}), slot: make(chan struct{}, 1),
		}
	}
	w := g.wave
	if w.cohort != cohort || w.mode != mode || w.roles[role] || w.interrupted() {
		w.abort()
		return nil, gateFailed
	}
	w.roles[role] = true
	w.active++
	if len(w.roles) == 4 {
		if mode[1] == '1' {
			// Reserve the only permit before waking any waiter. G assigns it
			// to a001; H assigns it to a separate, fixed-duration task.
			w.slot <- struct{}{}
		}
		w.start = time.Now()
		if mode[0] == 'H' && mode[1] == '1' {
			w.holderDone = make(chan struct{})
			go w.backgroundHolder()
		}
		close(w.ready)
	}
	return w, nil
}

// The caller reserved the slot synchronously. The holder needs no
// coordinator lock or request context and releases exactly that permit.
func (w *refusalWave) backgroundHolder() {
	defer close(w.holderDone)
	timer := time.NewTimer(time.Until(w.start.Add(gateDelay)))
	defer timer.Stop()
	select {
	case <-timer.C:
	case <-w.failed:
	}
	<-w.slot
}

func (w *refusalWave) interrupted() bool {
	select {
	case <-w.failed:
		return true
	default:
		return false
	}
}

// Called only under the coordinator lock.
func (w *refusalWave) abort() {
	if !w.interrupted() {
		close(w.failed)
	}
}

func (g *refusalCoordinator) leave(w *refusalWave, completed bool) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if !completed {
		w.abort()
	}
	w.active--
	if w.active == 0 {
		if w.holderDone != nil {
			<-w.holderDone
		}
		g.wave = nil
	}
}

func (w *refusalWave) wait(ctx context.Context, arrived time.Time, row *gateObservation) error {
	select {
	case <-ctx.Done():
		return status.FromContextError(ctx.Err()).Err()
	case <-w.failed:
		return gateFailed
	case <-w.ready:
	}
	row.Barrier = w.start.Sub(arrived).Microseconds()
	refused := row.Role == "a001"

	// Both prerequisites start at the barrier. A successful authorization
	// passes through the slot once, without holding it during its own delay.
	var own <-chan time.Time
	if (refused && w.mode[2] == '1') || (!refused && w.mode[3] == '1') {
		timer := time.NewTimer(time.Until(w.start.Add(gateDelay)))
		defer timer.Stop()
		own = timer.C
	}
	slot := w.slot
	if refused {
		slot = nil // Only successful orders queue for a permit.
	}
	waiting := time.Now()
	for slot != nil || own != nil {
		select {
		case <-ctx.Done():
			return status.FromContextError(ctx.Err()).Err()
		case <-w.failed:
			return gateFailed
		case slot <- struct{}{}:
			row.Slot = time.Since(waiting).Microseconds()
			<-slot
			slot = nil
		case <-own:
			if !refused {
				row.Own = time.Since(w.start).Microseconds()
			}
			own = nil
		}
	}
	if refused && w.mode[0] == 'G' && w.mode[1] == '1' {
		<-w.slot
	}
	// A fixed, independent straggler persists even after both original
	// waits clear. No slot is held during this additional work.
	if row.Role == "b003" && len(w.mode) > 4 {
		var extra time.Duration
		switch w.mode[4:] {
		case "+0":
			return nil
		case "+120":
			extra = 120 * time.Millisecond
		case "+240":
			extra = 240 * time.Millisecond
		default:
			return gateFailed
		}
		timer := time.NewTimer(extra)
		defer timer.Stop()
		select {
		case <-ctx.Done():
			return status.FromContextError(ctx.Err()).Err()
		case <-w.failed:
			return gateFailed
		case <-timer.C:
		}
	}
	return nil
}

func (g *refusalCoordinator) publish(w *refusalWave, row gateObservation) error {
	g.mu.Lock()
	defer g.mu.Unlock()
	if w.interrupted() {
		return gateFailed
	}
	if g.log == nil {
		file, err := os.OpenFile("gate.jsonl", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return status.Error(codes.Internal, "cannot create synthetic timing log")
		}
		g.log = json.NewEncoder(file)
	}
	if err := g.log.Encode(row); err != nil {
		return status.Error(codes.Internal, "cannot write synthetic timing")
	}
	return nil
}

func (f *fixtures) refusalGate(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (resp any, err error) {
	if info.FullMethod != pb.PaymentService_Charge_FullMethodName {
		return handler(ctx, req)
	}
	var user string
	defer func() { f.record("paymentservice.Charge", user, -1, err) }()
	users := metadata.ValueFromIncomingContext(ctx, "x-lab-post-order")
	if len(users) != 1 {
		return handler(ctx, req)
	}
	parts := gateSession.FindStringSubmatch(users[0])
	if parts == nil {
		return handler(ctx, req)
	}
	user = users[0]
	mode := probeCase(user)
	if !gateMode.MatchString(mode) {
		return handler(ctx, req)
	}
	p, ok := peer.FromContext(ctx)
	if !ok {
		return nil, gateFailed
	}
	addr, ok := p.Addr.(*net.TCPAddr)
	if !ok || !addr.IP.IsLoopback() || f.amounts {
		return nil, gateFailed
	}
	arrived := time.Now()
	row := gateObservation{Role: parts[1], Cohort: parts[2], Mode: mode}
	w, err := gate.join(mode, row.Role, row.Cohort)
	if err != nil {
		return nil, err
	}
	completed := false
	defer func() { gate.leave(w, completed) }()
	ctx, cancel := context.WithDeadline(ctx, w.deadline)
	defer cancel()
	if err := w.wait(ctx, arrived, &row); err != nil {
		return nil, err
	}
	if w.interrupted() || ctx.Err() != nil || probeCase(user) != mode {
		return nil, gateFailed
	}
	row.Total = time.Since(w.start).Microseconds()
	if row.Role == "a001" {
		err = status.Error(codes.Code(400), rejection)
	} else {
		resp, err = handler(ctx, req)
		if err != nil {
			return resp, err
		}
	}
	if problem := gate.publish(w, row); problem != nil {
		return nil, problem
	}
	completed = true
	return resp, err
}
