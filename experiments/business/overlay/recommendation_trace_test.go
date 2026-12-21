//go:build go1.25

// Frontend instrumentation only. The receiving fixture is a separate test
// oracle. Its labels, requests and replies are never input to the span reader.
package main

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"github.com/gorilla/mux"
	"github.com/sirupsen/logrus"
	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	sdk "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
)

type rpcSample struct {
	Method string `json:"method"`
	Start  int64  `json:"start_ms"`
	End    int64  `json:"end_ms"`
	Code   int64  `json:"code"`
}

type traceCase struct {
	Name   string      `json:"case"`
	Status int64       `json:"http"`
	Total  int64       `json:"total_ms"`
	Bytes  int64       `json:"response_bytes"`
	Cards  int         `json:"cards"`
	Calls  []rpcSample `json:"calls"`
}

func number(s sdk.ReadOnlySpan, field string) int64 {
	for _, a := range s.Attributes() {
		if string(a.Key) == field && a.Value.Type() == attribute.INT64 {
			return a.Value.AsInt64()
		}
	}
	return -1
}

// One isolated request, normalized relative to its HTTP start. Require the
// original IDs first, then discard them. Never use exporter completion order.
func readNative(spans []sdk.ReadOnlySpan) (traceCase, bool) {
	var row traceCase
	var h sdk.ReadOnlySpan
	seen := map[trace.SpanID]bool{}
	for _, s := range spans {
		id := s.SpanContext().SpanID()
		if !s.SpanContext().IsValid() || seen[id] {
			return row, false
		}
		seen[id] = true
		if s.SpanKind() == trace.SpanKindServer {
			if h != nil || s.Name() != "frontend" {
				return row, false
			}
			h = s
		}
	}
	if h == nil || !h.EndTime().After(h.StartTime()) || h.EndTime().Sub(h.StartTime())%time.Millisecond != 0 {
		return row, false
	}
	row.Total = h.EndTime().Sub(h.StartTime()).Milliseconds()
	row.Status = number(h, "http.status_code")
	row.Bytes = number(h, "http.response_content_length")
	for _, s := range spans {
		if s.SpanKind() == trace.SpanKindServer {
			continue
		}
		if s.SpanKind() != trace.SpanKindClient || s.SpanContext().TraceID() != h.SpanContext().TraceID() ||
			s.Parent().TraceID() != h.SpanContext().TraceID() || s.Parent().SpanID() != h.SpanContext().SpanID() {
			return row, false
		}
		a, b := s.StartTime().Sub(h.StartTime()), s.EndTime().Sub(h.StartTime())
		code := number(s, "rpc.grpc.status_code")
		if a < 0 || a >= b || s.EndTime().After(h.EndTime()) || a%time.Millisecond != 0 || b%time.Millisecond != 0 ||
			code < 0 || code > 16 || (code != 0) != (s.Status().Code == codes.Error) {
			return row, false
		}
		row.Calls = append(row.Calls, rpcSample{strings.TrimPrefix(s.Name(), "/"), a.Milliseconds(), b.Milliseconds(), code})
	}
	slices.SortFunc(row.Calls, func(a, b rpcSample) int { return cmp.Compare(a.Start, b.Start) })
	return row, true
}

func verifyNative(t *testing.T, spans []sdk.ReadOnlySpan, received []rpcSample) traceCase {
	t.Helper()
	row, ok := readNative(spans)
	if !ok || !slices.Equal(row.Calls, received) {
		t.Fatal("native client observations differ from independent receiver")
	}
	slices.Reverse(spans)
	reverse, ok := readNative(spans)
	if !ok || !slices.Equal(reverse.Calls, received) {
		t.Fatal("delivery order affected classification")
	}
	for i, s := range spans {
		if s.SpanKind() != trace.SpanKindClient {
			continue
		}
		original := tracetest.SpanStubFromReadOnlySpan(s)
		for _, change := range []func(*tracetest.SpanStub){
			func(b *tracetest.SpanStub) { b.Parent = trace.SpanContext{} },
			func(b *tracetest.SpanStub) { b.Parent = b.SpanContext },
			func(b *tracetest.SpanStub) { b.Attributes = nil },
			func(b *tracetest.SpanStub) { b.EndTime = b.StartTime },
		} {
			bad := original
			change(&bad)
			spans[i] = bad.Snapshot()
			if _, ok := readNative(spans); ok {
				t.Fatal("accepted invalid span")
			}
		}
		spans[i] = s
		break
	}
	return row
}

func nativeTrial(t *testing.T, name string) traceCase {
	t.Helper()
	f := &productRouteFixture{sku: "SKU", user: "viewer", ids: []string{"K7", "B2", "U4", "A9", "X8"}, neutral: true, listError: name == "list_error"}
	if name == "last_error" {
		f.miss = f.ids[4]
	}
	last := func(req any) bool {
		r, ok := req.(*pb.GetProductRequest)
		return ok && r.Id == f.ids[4]
	}
	recorder := tracetest.NewSpanRecorder()
	tp := sdk.NewTracerProvider(sdk.WithSpanProcessor(recorder), sdk.WithSampler(sdk.AlwaysSample()))
	defer tp.Shutdown(context.Background())
	prop := propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{})
	var received []rpcSample
	var mu sync.Mutex
	var origin time.Time
	receive := func(ctx context.Context, req any, info *grpc.UnaryServerInfo, next grpc.UnaryHandler) (any, error) {
		mu.Lock()
		defer mu.Unlock()
		start := time.Since(origin)
		delay := 2 * time.Millisecond
		switch r := req.(type) {
		case *pb.ListRecommendationsRequest:
			if name == "list" || name == "list_error" {
				delay += time.Second
			}
		case *pb.GetProductRequest:
			if name == "primary" && r.Id == f.sku || last(req) && (name == "last" || name == "last_error") {
				delay += time.Second
			}
			if name == "details" && r.Id != f.sku {
				delay += time.Second / 5
			}
		}
		time.Sleep(delay)
		reply, err := next(ctx, req)
		received = append(received, rpcSample{strings.TrimPrefix(info.FullMethod, "/"), start.Milliseconds(), time.Since(origin).Milliseconds(), int64(status.Code(err))})
		return reply, err
	}
	before := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		if name == "before_last" && last(req) {
			time.Sleep(time.Second)
		}
		return invoke(ctx, method, req, reply, cc, opts...)
	}
	listener := bufconn.Listen(1 << 16)
	server := grpc.NewServer(grpc.UnaryInterceptor(receive))
	pb.RegisterProductCatalogServiceServer(server, f)
	pb.RegisterCurrencyServiceServer(server, f)
	pb.RegisterCartServiceServer(server, f)
	pb.RegisterRecommendationServiceServer(server, f)
	pb.RegisterAdServiceServer(server, f)
	go server.Serve(listener)
	defer server.Stop()
	native := otelgrpc.UnaryClientInterceptor(otelgrpc.WithTracerProvider(tp), otelgrpc.WithPropagators(prop))
	conn, err := grpc.NewClient("passthrough:///route", grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithChainUnaryInterceptor(f.trace, before, native),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	fe := frontendServer{productCatalogSvcConn: conn, cartSvcConn: conn, currencySvcConn: conn, recommendationSvcConn: conn, adSvcConn: conn}
	router := mux.NewRouter()
	router.HandleFunc("/product/{id}", fe.productHandler).Methods(http.MethodGet)
	var logs bytes.Buffer
	logger := logrus.New()
	logger.SetOutput(&logs)
	regular := ensureSessionID(&logHandler{log: logger, next: router})
	handler := otelhttp.NewHandler(regular, "frontend", otelhttp.WithTracerProvider(tp), otelhttp.WithPropagators(prop))
	req := httptest.NewRequest(http.MethodGet, "/product/"+f.sku, nil)
	req.AddCookie(&http.Cookie{Name: cookieSessionID, Value: f.user})
	out := httptest.NewRecorder()
	writer := &waitWriter{ResponseWriter: out}
	if name == "write" {
		writer.delay = time.Second
	}
	mu.Lock()
	origin = time.Now()
	mu.Unlock()
	handler.ServeHTTP(writer, req)

	mu.Lock()
	defer mu.Unlock()
	row := verifyNative(t, recorder.Ended(), received)
	row.Name = name
	body := out.Body.String()
	links := regexp.MustCompile(`href="/product/([^"]+)"`).FindAllStringSubmatch(body, -1)
	row.Cards = len(links)
	failed := f.listError || f.miss != ""
	expected := []string{"GetProduct:primary", "GetSupportedCurrencies", "GetCart", "Convert", "ListRecommendations"}
	if !f.listError {
		expected = append(expected, "GetProduct:detail_1", "GetProduct:detail_2", "GetProduct:detail_3", "GetProduct:detail_4", "GetProduct:detail_5")
	}
	expected = append(expected, "GetAds")
	if !slices.Equal(f.row.Order, expected) || f.invalid || f.active || !f.row.SeedMatches || f.request == "" ||
		!strings.Contains(body, "request-id: "+f.request) || !strings.Contains(body, "</html>") ||
		strings.Contains(logs.String(), "failed to get product recommendations") != failed ||
		row.Bytes != int64(out.Body.Len()) || row.Status != int64(out.Code) || row.Total != time.Since(origin).Milliseconds() {
		t.Fatalf("%s: page, RPC history or HTTP observation mismatch (status %d, size %d vs %d)", name, row.Status, row.Bytes, out.Body.Len())
	}
	if row.Cards > 4 {
		t.Fatal("unexpected extra cards")
	}
	for i, link := range links {
		if link[1] != f.ids[i] {
			t.Fatal("unexpected product order")
		}
	}
	return row
}

func TestRecommendationTrace(t *testing.T) {
	if isPackagingServiceConfigured() {
		t.Fatal("optional network dependency enabled")
	}
	var rows []traceCase
	synctest.Test(t, func(t *testing.T) {
		for _, name := range []string{"control", "primary", "list", "details", "write", "last", "before_last", "last_error", "list_error"} {
			rows = append(rows, nativeTrial(t, name))
		}
	})
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Println("RECOMMENDATION_TRACE", string(data))
}
