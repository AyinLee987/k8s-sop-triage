//go:build go1.25

// Three independent sessions on one synthetic distributed trace. The receiver
// keeps only opaque run-local indices and the fields needed by the lab.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"regexp"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"github.com/google/uuid"
	"github.com/gorilla/mux"
	"github.com/sirupsen/logrus"
	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
	otlp "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	common "go.opentelemetry.io/proto/otlp/common/v1"
	wire "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

type pageSpan struct {
	ID     int    `json:"id"`
	Parent int    `json:"parent"`
	Method string `json:"method"`
	Start  int64  `json:"start_ns"`
	End    int64  `json:"end_ns"`
	Code   int64  `json:"code"`
	Bytes  int64  `json:"bytes,omitempty"`
}

type rpcReceipt struct {
	ID     int    `json:"id"`
	Method string `json:"method"`
	Code   int    `json:"code"`
	Detail int    `json:"detail,omitempty"`
}

type pageReceipt struct {
	Parent int          `json:"parent"`
	Status int          `json:"http"`
	Cards  int          `json:"cards"`
	Bytes  int          `json:"bytes"`
	RPC    []rpcReceipt `json:"received"`
}

type pageSink struct {
	otlp.UnimplementedTraceServiceServer
	sync.Mutex
	target             trace.TraceID
	aliases            map[trace.SpanID]int
	origin             int64
	reject             int
	rejected, arrivals int
	batches            [][]pageSpan
}

func (s *pageSink) index(id trace.SpanID) int {
	if !id.IsValid() {
		return 0
	}
	if n, ok := s.aliases[id]; ok {
		return n
	}
	n := len(s.aliases) + 1
	s.aliases[id] = n
	return n
}

func wireInt(sp *wire.Span, key string) int64 {
	var value int64 = -1
	for _, a := range sp.Attributes {
		if a.GetKey() != key {
			continue
		}
		entry, ok := a.GetValue().GetValue().(*common.AnyValue_IntValue)
		if !ok || value != -1 || entry.IntValue < 0 {
			return -1
		}
		value = entry.IntValue
	}
	return value
}

func wireString(sp *wire.Span, key, want string) bool {
	seen := false
	for _, a := range sp.Attributes {
		if a.GetKey() == key {
			if seen || a.GetValue().GetStringValue() != want {
				return false
			}
			seen = true
		}
	}
	return seen
}

// No retained metadata, headers, log text, request IDs or product IDs.
func (s *pageSink) Export(ctx context.Context, batch *otlp.ExportTraceServiceRequest) (*otlp.ExportTraceServiceResponse, error) {
	s.Lock()
	defer s.Unlock()
	invalid := status.Error(codes.InvalidArgument, "unexpected lab span")
	var rows []pageSpan
	rejected := 0
	for _, rs := range batch.ResourceSpans {
		for _, scope := range rs.ScopeSpans {
			for _, sp := range scope.Spans {
				s.arrivals++
				if s.arrivals > 128 || len(sp.TraceId) != 16 || trace.TraceID(sp.TraceId) != s.target ||
					len(sp.SpanId) != 8 || len(sp.ParentSpanId) != 8 || sp.DroppedAttributesCount != 0 {
					return nil, invalid
				}
				r := pageSpan{ID: s.index(trace.SpanID(sp.SpanId)), Parent: s.index(trace.SpanID(sp.ParentSpanId)),
					Start: int64(sp.StartTimeUnixNano) - s.origin, End: int64(sp.EndTimeUnixNano) - s.origin}
				if r.ID == 0 || r.Parent == 0 || r.ID == r.Parent {
					return nil, invalid
				}
				expectedStatus := wire.Status_STATUS_CODE_UNSET
				switch sp.Kind {
				case wire.Span_SPAN_KIND_SERVER:
					if sp.Name != "frontend" {
						return nil, invalid
					}
					r.Method = "GET /product"
					if !wireString(sp, "http.method", "GET") || !wireString(sp, "http.target", "/product/OLJCESPC7Z") {
						return nil, invalid
					}
					r.Code = wireInt(sp, "http.status_code")
					r.Bytes = wireInt(sp, "http.response_content_length")
					if r.Code != 200 || r.Bytes <= 0 {
						return nil, invalid
					}
				case wire.Span_SPAN_KIND_CLIENT:
					r.Method = strings.TrimPrefix(sp.Name, "/")
					if !strings.HasPrefix(r.Method, "hipstershop.") {
						return nil, invalid
					}
					r.Code = wireInt(sp, "rpc.grpc.status_code")
					if r.Code < 0 || r.Code > 16 {
						return nil, invalid
					}
					if r.Code != 0 {
						expectedStatus = wire.Status_STATUS_CODE_ERROR
					}
				default:
					return nil, invalid
				}
				if sp.GetStatus().GetCode() != expectedStatus {
					return nil, invalid
				}
				if r.ID == s.reject {
					s.rejected++
					rejected++
					continue
				}
				rows = append(rows, r)
			}
		}
	}
	s.batches = append(s.batches, rows)
	reply := &otlp.ExportTraceServiceResponse{}
	if rejected != 0 {
		reply.PartialSuccess = &otlp.ExportTracePartialSuccess{RejectedSpans: int64(rejected), ErrorMessage: "controlled omission"}
	}
	return reply, nil
}

func serveWire(t *testing.T, server *grpc.Server) string {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	go server.Serve(listener)
	t.Cleanup(server.Stop)
	return listener.Addr().String()
}

// Route by test session, never by the trace or its parent. Each fixture has
// its own listener and independent request log. Compare the propagated RPC ID.
func wireRoute(t *testing.T, ctx context.Context, sink *pageSink, user, mode string, partial bool, ticket *pageReceipt, log *logrus.Logger) http.Handler {
	f := &productRouteFixture{
		sku: "OLJCESPC7Z", user: user, ids: []string{"66VCHSJNUP", "1YMWWN1N4O", "L9ECAV7KIM", "2ZYFJ3GM2N", "0PUK6V6EV0"},
		neutral: true, listError: mode == "list",
	}
	if mode == "detail" {
		f.miss = f.ids[4]
	} else if mode == "first" {
		f.miss = f.ids[0]
	}
	receive := func(ctx context.Context, req any, info *grpc.UnaryServerInfo, next grpc.UnaryHandler) (any, error) {
		md, _ := metadata.FromIncomingContext(ctx)
		headers := md.Get("traceparent")
		if len(headers) != 1 {
			return nil, status.Error(codes.Internal, "missing transport context")
		}
		incoming := propagation.TraceContext{}.Extract(ctx, propagation.MapCarrier{"traceparent": headers[0]})
		sc := trace.SpanContextFromContext(incoming)
		if !sc.IsValid() || sc.TraceID() != sink.target {
			return nil, status.Error(codes.Internal, "wrong trace")
		}
		detail := 0
		if r, ok := req.(*pb.GetProductRequest); ok && r.Id != f.sku {
			detail = slices.Index(f.ids, r.Id) + 1
			if detail == 0 {
				return nil, status.Error(codes.Internal, "unknown item")
			}
		}
		out, err := next(ctx, req)
		sink.Lock()
		id := sink.index(sc.SpanID())
		ticket.RPC = append(ticket.RPC, rpcReceipt{id, strings.TrimPrefix(info.FullMethod, "/"), int(status.Code(err)), detail})
		// Select the one to omit before the client has finished the call.
		if partial && mode == "detail" && detail == 5 {
			sink.reject = id
		}
		sink.Unlock()
		return out, err
	}
	server := grpc.NewServer(grpc.UnaryInterceptor(receive))
	pb.RegisterProductCatalogServiceServer(server, f)
	pb.RegisterRecommendationServiceServer(server, f)
	pb.RegisterCurrencyServiceServer(server, f)
	pb.RegisterCartServiceServer(server, f)
	pb.RegisterAdServiceServer(server, f)
	var conn *grpc.ClientConn
	mustConnGRPC(ctx, &conn, serveWire(t, server))
	t.Cleanup(func() { conn.Close() })
	fe := frontendServer{productCatalogSvcConn: conn, cartSvcConn: conn, currencySvcConn: conn, recommendationSvcConn: conn, adSvcConn: conn}
	router := mux.NewRouter()
	router.HandleFunc("/product/{id}", fe.productHandler).Methods(http.MethodGet)
	return ensureSessionID(&logHandler{log: log, next: router})
}

func checkWireFields(t *testing.T) {
	t.Helper()
	// A missing or malformed status must never silently mean gRPC OK.
	const key = "rpc.grpc.status_code"
	number := &common.KeyValue{Key: key, Value: &common.AnyValue{Value: &common.AnyValue_IntValue{IntValue: 0}}}
	str := &common.KeyValue{Key: key, Value: &common.AnyValue{Value: &common.AnyValue_StringValue{StringValue: "0"}}}
	for _, attrs := range [][]*common.KeyValue{nil, {str}, {number, number}, {{Key: key}}} {
		if wireInt(&wire.Span{Attributes: attrs}, key) != -1 {
			t.Fatal("ambiguous RPC status accepted")
		}
	}
	if wireString(&wire.Span{Attributes: []*common.KeyValue{str, str}}, key, "0") {
		t.Fatal("ambiguous string accepted")
	}
}

// Only used in disposable checkouts. Never print response bodies or log fields.
type browserPage struct {
	Parent  int    `json:"parent"`
	HTTP    int    `json:"http"`
	Body    []byte `json:"body"`
	Session string `json:"session"`
}

type wireConditions struct {
	partial, capture, first bool
}

func collectWire(t *testing.T, opts wireConditions) {
	partial, capture := opts.partial, opts.capture
	checkWireFields(t)
	if isPackagingServiceConfigured() {
		t.Fatal("optional HTTP service enabled")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	sink := &pageSink{target: trace.TraceID{1, 2, 3, 4, 5, 6, 7, 8, 9}, aliases: map[trace.SpanID]int{}, origin: time.Now().UnixNano()}
	server := grpc.NewServer()
	otlp.RegisterTraceServiceServer(server, sink)
	t.Setenv("COLLECTOR_SERVICE_ADDR", serveWire(t, server))
	t.Setenv("OTEL_SERVICE_NAME", "frontend")
	t.Setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "4")
	t.Setenv("OTEL_BSP_SCHEDULE_DELAY", "60000")
	var faults atomic.Int32
	otel.SetErrorHandler(otel.ErrorHandlerFunc(func(err error) { faults.Add(1) }))
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
	app := new(frontendServer)
	tp, err := initTracing(logrus.New(), ctx, app)
	if err != nil {
		t.Fatal("tracing unavailable")
	}
	defer app.collectorConn.Close()
	users := []string{"visitor-a", "visitor-b", "visitor-c"}
	var logs bytes.Buffer
	log := productLogger(&logs, capture)
	pages := make([]browserPage, len(users))
	if capture {
		for i := range users {
			users[i] = "b05e0001" + uuid.NewString()[8:]
		}
	} else {
		log.SetOutput(io.Discard)
	}
	outcomes := []string{"ok", "list", "detail"}
	if opts.first {
		outcomes[2] = "first"
	}
	tickets := make([]pageReceipt, 3)
	handlers := map[string]http.Handler{}
	outgoing := make([]string, 3)
	for i, user := range users {
		parent := trace.SpanID{0xa1, byte(i)}
		tickets[i].Parent = sink.index(parent)
		outgoing[i] = "00-" + sink.target.String() + "-" + parent.String() + "-01"
		handlers[user] = wireRoute(t, ctx, sink, user, outcomes[i], partial, &tickets[i], log)
	}
	arrived, release := make(chan struct{}, 3), make(chan struct{})
	router := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c, err := r.Cookie(cookieSessionID)
		if err != nil || handlers[c.Value] == nil {
			w.WriteHeader(400)
			return
		}
		arrived <- struct{}{}
		select {
		case <-release:
			handlers[c.Value].ServeHTTP(w, r)
		case <-ctx.Done():
			w.WriteHeader(503)
		}
	})
	srv := httptest.NewServer(otelhttp.NewHandler(router, "frontend"))
	defer srv.Close()
	client := srv.Client()
	var wg sync.WaitGroup
	for i, user := range users {
		wg.Add(1)
		go func() {
			defer wg.Done()
			req, err := http.NewRequestWithContext(ctx, "GET", srv.URL+"/product/OLJCESPC7Z", nil)
			if err != nil {
				t.Error("request setup")
				return
			}
			req.Header.Set("Traceparent", outgoing[i])
			req.AddCookie(&http.Cookie{Name: cookieSessionID, Value: user})
			resp, err := client.Do(req)
			if err != nil {
				t.Error("product fetch")
				return
			}
			defer resp.Body.Close()
			body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
			if err != nil || !strings.Contains(string(body), "session-id: "+user) || !strings.Contains(string(body), "</html>") {
				t.Error("incomplete page")
				return
			}
			if capture {
				// Read the request paired by the HTTP client with this response,
				// independent of the service interceptor or the expected ticket.
				carrier := propagation.HeaderCarrier(resp.Request.Header)
				sc := trace.SpanContextFromContext(propagation.TraceContext{}.Extract(ctx, carrier))
				cookie, err := resp.Request.Cookie(cookieSessionID)
				if err != nil || cookie.Value != user || !sc.IsValid() || sc.TraceID() != sink.target || resp.Request != req {
					t.Error("missing browser link")
					return
				}
				sink.Lock()
				pages[i] = browserPage{sink.index(sc.SpanID()), resp.StatusCode, body, cookie.Value}
				sink.Unlock()
			}
			tickets[i].Status = resp.StatusCode
			tickets[i].Bytes = len(body)
			tickets[i].Cards = len(regexp.MustCompile(`href="/product/([^"]+)"`).FindAll(body, -1))
		}()
	}
	for range users {
		select {
		case <-arrived:
		case <-ctx.Done():
			wg.Wait()
			t.Fatal("requests did not overlap")
		}
	}
	close(release)
	wg.Wait()
	if t.Failed() {
		return
	}
	flushed := tp.ForceFlush(ctx) == nil
	stopped := tp.Shutdown(ctx) == nil
	sink.Lock()
	defer sink.Unlock()
	result := map[string]any{"batches": sink.batches, "tickets": tickets, "offered": sink.arrivals, "rejected": sink.rejected,
		"sdk_errors": faults.Load(), "flushed": flushed, "stopped": stopped}
	if capture {
		slices.Reverse(pages)
		local, err := json.Marshal(map[string]any{"pages": pages, "logs": logs.Bytes()})
		if err != nil || os.WriteFile("product_pages.local.json", local, 0600) != nil {
			t.Fatal("could not preserve temporary client observations")
		}
	}
	data, err := json.Marshal(result)
	if err != nil {
		t.Fatal("cannot encode observations")
	}
	fmt.Println("PRODUCT_WIRE", string(data))
}

func TestProductWire(t *testing.T)       { collectWire(t, wireConditions{}) }
func TestProductWireLoss(t *testing.T)   { collectWire(t, wireConditions{partial: true}) }
func TestProductCrossCheck(t *testing.T) { collectWire(t, wireConditions{capture: true}) }
func TestProductCrossCheckLoss(t *testing.T) {
	collectWire(t, wireConditions{capture: true, partial: true})
}
func TestProductCrossCheckFirst(t *testing.T) {
	collectWire(t, wireConditions{capture: true, first: true})
}
