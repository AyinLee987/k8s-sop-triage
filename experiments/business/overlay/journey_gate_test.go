// Call the real fixture handlers and event encoder with an in-memory cart.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const (
	journeyUser  = "b05e0001-1234-4000-a222-000000000000"
	journeyOther = "b05e0001-1234-4000-a222-000000000001"
)

type journeyCart struct {
	pb.CartServiceClient
	mu    sync.Mutex
	added map[string]bool
	fail  error
}

func (c *journeyCart) AddItem(_ context.Context, r *pb.AddItemRequest, _ ...grpc.CallOption) (*pb.Empty, error) {
	if c.fail != nil {
		return nil, c.fail
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.added == nil {
		c.added = make(map[string]bool)
	}
	c.added[r.UserId] = true
	return &pb.Empty{}, nil
}

func (c *journeyCart) GetCart(_ context.Context, r *pb.GetCartRequest, _ ...grpc.CallOption) (*pb.Cart, error) {
	cart := &pb.Cart{UserId: r.UserId}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.added[r.UserId] {
		cart.Items = []*pb.CartItem{{ProductId: "fixture-only", Quantity: 1}}
	}
	return cart, nil
}

func journeyControl(t *testing.T, mode string, age int64) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "probe.control")
	if err := os.WriteFile(path, []byte(fmt.Sprintf("%s %d", mode, time.Now().Unix()-age)), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("BOUTIQUE_PROBE_CONTROL", path)
}

func journeyFixture() (*fixtures, *bytes.Buffer) {
	var events bytes.Buffer
	return &fixtures{cart: &journeyCart{}, events: json.NewEncoder(&events), sessions: map[string]int{}}, &events
}

func journeyAdd(f *fixtures, user string) error {
	info := &grpc.UnaryServerInfo{FullMethod: pb.CartService_AddItem_FullMethodName}
	_, err := f.journeyGate(context.Background(), &pb.AddItemRequest{UserId: user}, info, func(ctx context.Context, req any) (any, error) {
		return f.AddItem(ctx, req.(*pb.AddItemRequest))
	})
	return err
}

func journeyRead(ctx context.Context, f *fixtures, user string) (int, error) {
	info := &grpc.UnaryServerInfo{FullMethod: pb.CartService_GetCart_FullMethodName}
	value, err := f.journeyGate(ctx, &pb.GetCartRequest{UserId: user}, info, func(ctx context.Context, req any) (any, error) {
		return f.GetCart(ctx, req.(*pb.GetCartRequest))
	})
	if err != nil {
		return -1, err
	}
	return len(value.(*pb.Cart).Items), nil
}

func journeyCheckEvents(t *testing.T, stream *bytes.Buffer, want ...string) {
	t.Helper()
	var got []string
	for _, line := range bytes.Split(bytes.TrimSpace(stream.Bytes()), []byte("\n")) {
		var event map[string]any
		if json.Unmarshal(line, &event) != nil || bytes.Contains(line, []byte("b05e0001-")) || bytes.Contains(line, []byte("fixture-only")) {
			t.Fatal("invalid or identifying event")
		}
		method := event["method"].(string)
		if strings.HasPrefix(method, "journey.") && (len(event) != 3 || event["session"] == nil || event["status"] == nil) {
			t.Fatal("unexpected fault payload")
		}
		got = append(got, fmt.Sprintf("%s %s %v", method, event["status"], event["session"]))
	}
	if !slices.Equal(got, want) {
		t.Fatalf("events %v, want %v", got, want)
	}
}

func TestJourneyGateFaults(t *testing.T) {
	const add = "cartservice.AddItem OK 1"
	const read = "cartservice.GetCart OK 1"
	var writeError string
	for _, tc := range []struct {
		mode            string
		first, checkout int
		events          []string
	}{
		{"Jbefore", 0, 0, []string{"journey.before Unavailable 1", read, read}},
		{"Jafter", 1, 1, []string{add, "journey.after Unavailable 1", read, read}},
		{"Jview", -1, 1, []string{add, "journey.view Unavailable 1", read}},
		{"Jslow", 1, 1, []string{add, "journey.slow OK 1", read, read}},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			journeyControl(t, tc.mode, 0)
			f, events := journeyFixture()
			err := journeyAdd(f, journeyUser)
			if tc.mode == "Jbefore" || tc.mode == "Jafter" {
				if status.Code(err) != codes.Unavailable || (writeError != "" && writeError != err.Error()) {
					t.Fatal("write faults must return the same Unavailable")
				}
				writeError = err.Error()
			} else if err != nil {
				t.Fatal(err)
			}
			start := time.Now()
			first, err := journeyRead(context.Background(), f, journeyUser)
			if first != tc.first || (tc.mode == "Jview" && status.Code(err) != codes.Unavailable) {
				t.Fatal("wrong first read")
			}
			if tc.mode == "Jslow" && time.Since(start) < 210*time.Millisecond {
				t.Fatal("first read was not delayed")
			}
			if n, err := journeyRead(context.Background(), f, journeyUser); err != nil || n != tc.checkout {
				t.Fatal("unexpected checkout read")
			}
			journeyCheckEvents(t, events, tc.events...)
			// Even a repeated write in the same journey cannot rearm a fault.
			if err := journeyAdd(f, journeyUser); err != nil {
				t.Fatal(err)
			}
			if _, err := journeyRead(context.Background(), f, journeyUser); err != nil || bytes.Count(events.Bytes(), []byte("journey.")) != 1 {
				t.Fatal("replayed fault")
			}
		})
	}
}

func TestJourneyGateBypass(t *testing.T) {
	for _, tc := range []struct {
		mode, user string
		age        int64
	}{
		{"Jbefore", "viewer", 0}, {"Jbefore", "b05e0001-incomplete", 0},
		{"Jbefore", journeyUser, 60}, {"Jbefore", journeyUser, -60}, {"other", journeyUser, 0},
	} {
		journeyControl(t, tc.mode, tc.age)
		f, events := journeyFixture()
		if err := journeyAdd(f, tc.user); err != nil {
			t.Fatal(err)
		}
		journeyCheckEvents(t, events, "cartservice.AddItem OK 1")
	}
	journeyControl(t, "Jbefore", 0)
	f, events := journeyFixture()
	for _, tc := range []struct {
		method string
		req    any
	}{
		{pb.CartService_EmptyCart_FullMethodName, &pb.EmptyCartRequest{UserId: journeyUser}},
		{pb.PaymentService_Charge_FullMethodName, &pb.AddItemRequest{UserId: journeyUser}},
		{pb.CartService_AddItem_FullMethodName, &pb.GetCartRequest{UserId: journeyUser}},
	} {
		res, err := f.journeyGate(context.Background(), tc.req, &grpc.UnaryServerInfo{FullMethod: tc.method},
			func(_ context.Context, req any) (any, error) { return req, nil })
		if err != nil || res != tc.req || events.Len() != 0 {
			t.Fatal("unrelated request intercepted")
		}
	}
}

func TestJourneyGateFailedAdd(t *testing.T) {
	for _, mode := range []string{"Jafter", "Jview", "Jslow"} {
		journeyControl(t, mode, 0)
		f, events := journeyFixture()
		fail := status.Error(codes.Internal, "synthetic failed write")
		f.cart.(*journeyCart).fail = fail
		if journeyAdd(f, journeyUser) != fail {
			t.Fatal("masked a handler failure")
		}
		if n, err := journeyRead(context.Background(), f, journeyUser); err != nil || n != 0 {
			t.Fatal("armed after failed add")
		}
		journeyCheckEvents(t, events, "cartservice.AddItem Internal 1", "cartservice.GetCart OK 1")
	}
}

func TestJourneyGateScopedView(t *testing.T) {
	journeyControl(t, "Jview", 0)
	f, events := journeyFixture()
	if _, err := journeyRead(context.Background(), f, journeyOther); err != nil {
		t.Fatal(err)
	}
	if _, err := journeyRead(context.Background(), f, journeyUser); err != nil {
		t.Fatal(err)
	}
	if err := journeyAdd(f, journeyUser); err != nil {
		t.Fatal(err)
	}
	if _, err := journeyRead(context.Background(), f, journeyOther); err != nil {
		t.Fatal(err)
	}
	if _, err := journeyRead(context.Background(), f, journeyUser); status.Code(err) != codes.Unavailable {
		t.Fatal("lost scoped fault")
	}
	journeyCheckEvents(t, events, "cartservice.GetCart OK 1", "cartservice.GetCart OK 2", "cartservice.AddItem OK 2",
		"cartservice.GetCart OK 1", "journey.view Unavailable 2")
}

func TestJourneyGateRevokedView(t *testing.T) {
	journeyControl(t, "Jview", 0)
	f, events := journeyFixture()
	if err := journeyAdd(f, journeyUser); err != nil {
		t.Fatal(err)
	}
	journeyControl(t, "Jview", 60)
	if _, err := journeyRead(context.Background(), f, journeyUser); err != nil {
		t.Fatal("expired control")
	}
	journeyControl(t, "Jview", 0)
	if _, err := journeyRead(context.Background(), f, journeyUser); err != nil {
		t.Fatal("stale fault")
	}
	journeyCheckEvents(t, events, "cartservice.AddItem OK 1", "cartservice.GetCart OK 1", "cartservice.GetCart OK 1")
}

func TestJourneyGateRevokedDuringAdd(t *testing.T) {
	journeyControl(t, "Jafter", 0)
	f, events := journeyFixture()
	info := &grpc.UnaryServerInfo{FullMethod: pb.CartService_AddItem_FullMethodName}
	req := &pb.AddItemRequest{UserId: journeyUser}
	res, err := f.journeyGate(context.Background(), req, info, func(ctx context.Context, r any) (any, error) {
		journeyControl(t, "Jafter", 60)
		return f.AddItem(ctx, r.(*pb.AddItemRequest))
	})
	if err != nil || res == nil {
		t.Fatal("expired control obscured a successful add")
	}
	journeyCheckEvents(t, events, "cartservice.AddItem OK 1")
}

func TestJourneyGateCanceledSlowRead(t *testing.T) {
	journeyControl(t, "Jslow", 0)
	f, events := journeyFixture()
	if err := journeyAdd(f, journeyUser); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := journeyRead(ctx, f, journeyUser); status.Code(err) != codes.Canceled {
		t.Fatal("canceled read did not stop")
	}
	if n, err := journeyRead(context.Background(), f, journeyUser); err != nil || n != 1 {
		t.Fatal("later read failed after cancellation")
	}
	journeyCheckEvents(t, events, "cartservice.AddItem OK 1", "cartservice.GetCart OK 1")
}

func TestJourneyGateConcurrentReads(t *testing.T) {
	journeyControl(t, "Jview", 0)
	f, events := journeyFixture()
	if err := journeyAdd(f, journeyUser); err != nil {
		t.Fatal(err)
	}
	results := make(chan error, 8)
	for range cap(results) {
		go func() {
			_, err := journeyRead(context.Background(), f, journeyUser)
			results <- err
		}()
	}
	failed := 0
	for range cap(results) {
		err := <-results
		if status.Code(err) == codes.Unavailable {
			failed++
		} else if err != nil {
			t.Fatal(err)
		}
	}
	if failed != 1 || bytes.Count(events.Bytes(), []byte("journey.view")) != 1 {
		t.Fatal("concurrent fault count")
	}
}

func burstUser(role byte, n int) string {
	return fmt.Sprintf("b05e0001-%c012-4567-89ab-%012x", role, n)
}

func burstArrivals(t *testing.T, f *fixtures, n int) {
	t.Helper()
	until := time.Now().Add(2 * time.Second)
	for time.Now().Before(until) {
		f.mu.Lock()
		ready := f.burst != nil && len(f.burst.waiting) == n
		f.mu.Unlock()
		if ready {
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatal("missing burst participants")
}

func TestJourneyBurst(t *testing.T) {
	journeyControl(t, "Jburst", 0)
	f, events := journeyFixture()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	for batch := range 3 {
		var users []string
		for i, role := range "dadadadad" {
			users = append(users, burstUser(byte(role), batch*10+i))
		}
		// Hold back an add in the first cohort and a view in the next.
		last := 7 + batch%2
		results := make(chan error, 9)
		launch := func(user string) {
			go func() {
				if user[9] == 'a' {
					if n, err := journeyRead(ctx, f, user); err != nil || n != 0 {
						results <- fmt.Errorf("product read was intercepted")
						return
					}
					if err := journeyAdd(f, user); err != nil {
						results <- fmt.Errorf("add was intercepted")
						return
					}
				}
				_, err := journeyRead(ctx, f, user)
				results <- err
			}()
		}
		for i, user := range users {
			if i != last {
				launch(user)
			}
		}
		burstArrivals(t, f, 8)
		extra := burstUser(users[batch][9], 100+batch)
		if batch == 1 && journeyAdd(f, extra) != nil {
			t.Fatal("unexpected write error")
		}
		for _, user := range []string{users[0], users[1], extra, journeyUser, burstUser('a', 99)} {
			if _, err := journeyRead(ctx, f, user); err != nil {
				t.Fatal("unrelated or repeated read took a seat")
			}
		}
		if len(results) != 0 {
			t.Fatal("released an incomplete cohort")
		}
		// The final read in a third cohort has already been canceled. It
		// must invalidate all eight waiters before any failure is recorded.
		if batch == 2 {
			if err := journeyAdd(f, users[last]); err != nil {
				t.Fatal(err)
			}
			stopped, stop := context.WithCancel(ctx)
			stop()
			if _, err := journeyRead(stopped, f, users[last]); status.Code(err) != codes.Canceled {
				t.Fatal("ignored cancellation at last arrival")
			}
			for range 8 {
				if status.Code(<-results) != codes.Aborted {
					t.Fatal("canceled last arrival released a sample")
				}
			}
			break
		}
		launch(users[last])
		for range 9 {
			if err := <-results; status.Code(err) != codes.Unavailable {
				t.Fatalf("expected a grouped failure, got %v", err)
			}
		}
		for i, user := range users {
			if n, err := journeyRead(ctx, f, user); err != nil || n != i%2 {
				t.Fatal("subsequent read or checkout was affected")
			}
		}
	}
	seen := make(map[any]bool)
	for _, line := range bytes.Split(bytes.TrimSpace(events.Bytes()), []byte("\n")) {
		var event map[string]any
		if json.Unmarshal(line, &event) != nil || bytes.Contains(line, []byte("b05e0001-")) {
			t.Fatal("invalid event")
		}
		if event["method"] == "journey.burst" {
			id := event["session"]
			if id == nil || seen[id] || len(event) != 3 || event["status"] != "Unavailable" {
				t.Fatal("invalid burst event")
			}
			seen[id] = true
		}
	}
	if len(seen) != 18 {
		t.Fatal("expected two independent cohorts")
	}
}

func TestJourneyBurstInterrupted(t *testing.T) {
	for _, reason := range []string{"cancel", "revoke", "timeout"} {
		t.Run(reason, func(t *testing.T) {
			journeyControl(t, "Jburst", 0)
			f, events := journeyFixture()
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			results := make(chan codes.Code, 2)
			for i, c := range []context.Context{ctx, context.Background()} {
				go func() {
					_, err := journeyRead(c, f, burstUser('d', i))
					results <- status.Code(err)
				}()
			}
			burstArrivals(t, f, 2)
			want := []codes.Code{codes.Aborted, codes.Aborted}
			switch reason {
			case "cancel":
				cancel()
				want[0] = codes.Canceled
			case "revoke":
				if err := os.Remove(os.Getenv("BOUTIQUE_PROBE_CONTROL")); err != nil {
					t.Fatal(err)
				}
			case "timeout":
				f.mu.Lock()
				f.burst.deadline = time.Now().Add(-time.Second)
				f.mu.Unlock()
				want[0], want[1] = codes.DeadlineExceeded, codes.DeadlineExceeded
			}
			got := []codes.Code{<-results, <-results}
			slices.Sort(got)
			if !slices.Equal(got, want) || events.Len() != 0 {
				t.Fatal("interrupted burst must not create a sample")
			}
			journeyControl(t, "Jburst", 0)
			if _, err := journeyRead(context.Background(), f, burstUser('d', 0)); err != nil {
				t.Fatal("replayed an interrupted burst")
			}
		})
	}
}

func TestJourneyBurstBypass(t *testing.T) {
	f, events := journeyFixture()
	for i, control := range []struct {
		mode string
		age  int64
	}{{"JburstX", 0}, {"Jburst", 60}, {"Jburst", -60}} {
		journeyControl(t, control.mode, control.age)
		if _, err := journeyRead(context.Background(), f, burstUser('d', i)); err != nil {
			t.Fatal("invalid control")
		}
	}
	journeyControl(t, "Jburst", 0)
	user := burstUser('a', 1)
	fail := status.Error(codes.Internal, "failed add")
	f.cart.(*journeyCart).fail = fail
	if journeyAdd(f, user) != fail {
		t.Fatal("masked an add failure")
	}
	for _, id := range []string{user, "b05e0001-d012-invalid", "other", journeyUser} {
		if _, err := journeyRead(context.Background(), f, id); err != nil {
			t.Fatal("unarmed read blocked")
		}
	}
	if bytes.Contains(events.Bytes(), []byte("journey.")) {
		t.Fatal("unexpected burst event")
	}
}
