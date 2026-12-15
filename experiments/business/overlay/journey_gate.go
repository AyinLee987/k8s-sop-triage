// Compiled only into a disposable loopback fixture. Each synthetic journey
// uses a fresh session. A consumed fault stays spent for that session.
package main

import (
	"context"
	"regexp"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

var journeySession = regexp.MustCompile("^b05e0001-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

// The experiment launches one cohort at a time. Five direct views and
// four redirects share a single deadline, starting at the first arrival.
type journeyBurst struct {
	done     chan struct{}
	poll     *time.Ticker
	deadline time.Time
	waiting  []context.Context
	views    int
	err      error
}

// A canceled participant invalidates the whole cohort, even if the ninth
// read arrives before the canceled goroutine gets scheduled.
func (f *fixtures) checkBurst(b *journeyBurst, user string, last bool) {
	active := probeCase(user) == "Jburst"
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.burst != b {
		return
	}
	switch {
	case !active:
		b.err = status.Error(codes.Aborted, "synthetic cart control revoked")
	case !time.Now().Before(b.deadline):
		b.err = status.Error(codes.DeadlineExceeded, "incomplete synthetic cart cohort")
	default:
		for _, ctx := range b.waiting {
			if ctx.Err() != nil {
				b.err = status.Error(codes.Aborted, "synthetic cart cohort canceled")
				break
			}
		}
	}
	if last || b.err != nil {
		f.burst = nil
		b.poll.Stop()
		close(b.done)
	}
}

// A full lane is never filled from the other lane. Extra visitors pass
// through, and no later read from a spent session can fill another seat.
func (f *fixtures) waitBurst(ctx context.Context, user string) (bool, error) {
	f.mu.Lock()
	b := f.burst
	if b == nil {
		b = &journeyBurst{
			done:     make(chan struct{}),
			poll:     time.NewTicker(50 * time.Millisecond),
			deadline: time.Now().Add(10 * time.Second),
		}
		f.burst = b
	}
	view := user[9] == 'd'
	if (view && b.views == 5) || (!view && len(b.waiting)-b.views == 4) {
		f.mu.Unlock()
		return false, nil
	}
	if view {
		b.views++
	}
	b.waiting = append(b.waiting, ctx)
	last := len(b.waiting) == 9
	f.mu.Unlock()

	if last {
		f.checkBurst(b, user, true)
	}
	for {
		select {
		case <-b.done:
			if ctx.Err() != nil {
				return false, status.FromContextError(ctx.Err()).Err()
			}
			return b.err == nil, b.err
		case <-ctx.Done():
			f.checkBurst(b, user, false)
			return false, status.FromContextError(ctx.Err()).Err()
		case <-b.poll.C:
			f.checkBurst(b, user, false)
		}
	}
}

// The fixture also uses mu for record. Never hold it across a handler, a
// record call or a wait. A blank entry means no further fault is available.
func (f *fixtures) startJourney(user, mode string) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	if _, used := f.journey[user]; used {
		return false
	}
	if f.journey == nil {
		f.journey = make(map[string]string)
	}
	if mode == "Jbefore" || mode == "Jafter" {
		mode = ""
	}
	f.journey[user] = mode
	return true
}

func (f *fixtures) takeJourneyRead(user string) string {
	f.mu.Lock()
	defer f.mu.Unlock()
	mode := f.journey[user]
	if mode != "" {
		f.journey[user] = ""
	}
	return mode
}

func (f *fixtures) journeyUnavailable(method, user string) (any, error) {
	err := status.Error(codes.Unavailable, "synthetic cart unavailable")
	f.record(method, user, -1, err)
	return nil, err
}

func (f *fixtures) journeyGate(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
	switch info.FullMethod {
	case pb.CartService_AddItem_FullMethodName:
		add, ok := req.(*pb.AddItemRequest)
		if !ok || !journeySession.MatchString(add.GetUserId()) {
			return handler(ctx, req)
		}
		user := add.GetUserId()
		mode := probeCase(user)
		switch mode {
		case "Jbefore":
			if f.startJourney(user, mode) {
				return f.journeyUnavailable("journey.before", user)
			}
		case "Jafter", "Jview", "Jslow", "Jburst":
			if mode == "Jburst" && user[9] != 'a' {
				return handler(ctx, req)
			}
			res, err := handler(ctx, req)
			if err != nil || probeCase(user) != mode || (mode == "Jburst" && ctx.Err() != nil) {
				return res, err
			}
			first := f.startJourney(user, mode)
			if first && mode == "Jafter" {
				return f.journeyUnavailable("journey.after", user)
			}
			return res, err
		}
	case pb.CartService_GetCart_FullMethodName:
		get, ok := req.(*pb.GetCartRequest)
		if !ok || !journeySession.MatchString(get.GetUserId()) {
			return handler(ctx, req)
		}
		user := get.GetUserId()
		// Consume even if the control expired or changed. The caller checks
		// that the redirect reached GetCart before checkout did.
		mode := f.takeJourneyRead(user)
		if mode == "" && user[9] != 'd' {
			return handler(ctx, req)
		}
		control := probeCase(user)
		if control == "Jburst" && user[9] == 'd' && f.startJourney(user, "") {
			mode = control
		}
		if mode == "" || control != mode {
			return handler(ctx, req)
		}
		switch mode {
		case "Jburst":
			ready, err := f.waitBurst(ctx, user)
			if err != nil {
				return nil, err
			}
			if ready {
				return f.journeyUnavailable("journey.burst", user)
			}
		case "Jview":
			return f.journeyUnavailable("journey.view", user)
		case "Jslow":
			timer := time.NewTimer(220 * time.Millisecond)
			defer timer.Stop()
			select {
			case <-ctx.Done():
				return nil, status.FromContextError(ctx.Err()).Err()
			case <-timer.C:
				f.record("journey.slow", user, -1, nil)
			}
		}
	}
	return handler(ctx, req)
}
