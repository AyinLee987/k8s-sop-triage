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
		case "Jafter", "Jview", "Jslow":
			res, err := handler(ctx, req)
			if err != nil || probeCase(user) != mode {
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
		if mode == "" || probeCase(user) != mode {
			return handler(ctx, req)
		}
		switch mode {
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
