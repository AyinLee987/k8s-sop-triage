//go:build go1.25

// Run only on a checked checkoutservice copy. Original JSON stays in memory.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"path"
	"slices"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"google.golang.org/grpc"
)

var paidSteps = []string{"GetCart", "GetProduct", "Convert", "GetQuote", "Convert", "Charge", "ShipOrder", "EmptyCart", "SendOrderConfirmation"}

type paidClock struct {
	mu             sync.Mutex
	target         int
	delay          time.Duration
	send, receive  []string
	client, server []time.Duration
	started        []time.Time
}

func (p *paidClock) listen(ctx context.Context, req any, info *grpc.UnaryServerInfo, fn grpc.UnaryHandler) (any, error) {
	name := path.Base(info.FullMethod)
	p.mu.Lock()
	i := len(p.receive)
	p.receive = append(p.receive, name)
	p.mu.Unlock()
	if name == "Convert" {
		arg, ok := req.(*pb.CurrencyConversionRequest)
		if !ok || !((i == 2 && arg.From.GetUnits() == 5) || (i == 4 && arg.From.GetUnits() == 2)) {
			return nil, fmt.Errorf("unexpected currency stage")
		}
	}
	at := time.Now()
	if i == p.target {
		time.Sleep(p.delay)
	}
	reply, err := fn(ctx, req)
	if err == nil && reply != nil {
		p.mu.Lock()
		p.server = append(p.server, time.Since(at))
		p.mu.Unlock()
	}
	return reply, err
}

func (p *paidClock) invoke(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, fn grpc.UnaryInvoker, options ...grpc.CallOption) error {
	at := time.Now()
	p.send = append(p.send, path.Base(method))
	p.started = append(p.started, at)
	err := fn(ctx, method, req, reply, cc, options...)
	if err == nil {
		p.client = append(p.client, time.Since(at))
	}
	return err
}

type paidResult struct {
	Paid   int64           `json:"paid_ns"`
	Tail   int64           `json:"tail_ns"`
	Charge int64           `json:"charge_start_ns"`
	Client []time.Duration `json:"client_ns"`
	Server []time.Duration `json:"server_ns"`
}

func paidTrial(t *testing.T, target int, wait time.Duration) paidResult {
	t.Helper()
	p := &paidClock{target: target, delay: wait}
	svc := contextCheckout(t, p.listen, p.invoke)
	var out bytes.Buffer
	log.SetOutput(&out)
	defer log.SetOutput(io.Discard)
	start := time.Now()
	resp, err := svc.PlaceOrder(context.Background(), sameOrder())
	end := time.Now()
	if !validOrder(resp, err) {
		t.Fatal("order did not finish")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	n := len(paidSteps)
	if !slices.Equal(p.send, paidSteps) || !slices.Equal(p.receive, paidSteps) || len(p.client) != n || len(p.server) != n {
		t.Fatal("missing, repeated or unexpected checkout call")
	}
	for i := range n {
		expected := time.Duration(0)
		if i == target {
			expected = wait
		}
		if p.client[i] != expected || p.server[i] != expected {
			t.Fatal("wait did not stay inside one RPC")
		}
	}
	// Decode timestamps as the log reader would. Do not export request fields.
	decoder := json.NewDecoder(&out)
	stamps := [3]time.Time{}
	for i, prefix := range []string{"[PlaceOrder] user_id=\"", "payment went through (transaction_id: ", "order confirmation email sent to \""} {
		var entry struct {
			Timestamp         time.Time
			Severity, Message string
		}
		if decoder.Decode(&entry) != nil || entry.Severity != "info" || !strings.HasPrefix(entry.Message, prefix) {
			t.Fatal("unexpected checkout marker")
		}
		stamps[i] = entry.Timestamp
	}
	if decoder.Decode(new(any)) != io.EOF || !start.Equal(stamps[0]) || !end.Equal(stamps[2]) || !p.started[6].Equal(stamps[1]) {
		t.Fatal("incorrect log or payment boundary")
	}
	return paidResult{stamps[1].Sub(stamps[0]).Nanoseconds(), stamps[2].Sub(stamps[1]).Nanoseconds(), p.started[5].Sub(start).Nanoseconds(), p.client, p.server}
}

func TestCheckoutPaidWait(t *testing.T) {
	var rows []paidResult
	for _, ms := range []int{183, 868} {
		for step := -1; step < len(paidSteps); step++ {
			synctest.Test(t, func(t *testing.T) {
				rows = append(rows, paidTrial(t, step, time.Duration(ms)*time.Millisecond))
			})
		}
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("could not encode timing controls")
	}
	fmt.Println("CHECKOUT_PAID_WAIT", string(data))
}
