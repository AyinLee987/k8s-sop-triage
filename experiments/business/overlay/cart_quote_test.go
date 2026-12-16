// Drive the pinned empty-cart handler. Only validated synthetic fields leave this process.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"path"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"github.com/gorilla/mux"
	"github.com/sirupsen/logrus"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/tap"
	"google.golang.org/grpc/test/bufconn"
)

type quoteFixture struct {
	pb.UnimplementedCurrencyServiceServer
	pb.UnimplementedCartServiceServer
	pb.UnimplementedRecommendationServiceServer
	pb.UnimplementedShippingServiceServer
	name     string
	admitted atomic.Int32
	handled  atomic.Int32
}

func (*quoteFixture) GetSupportedCurrencies(context.Context, *pb.Empty) (*pb.GetSupportedCurrenciesResponse, error) {
	return &pb.GetSupportedCurrenciesResponse{CurrencyCodes: []string{"USD"}}, nil
}

func (f *quoteFixture) GetCart(_ context.Context, r *pb.GetCartRequest) (*pb.Cart, error) {
	if r.UserId != "viewer" {
		return nil, status.Error(codes.InvalidArgument, "unexpected session")
	}
	if f.name == "cart_error" {
		return nil, status.Error(codes.Unavailable, "synthetic failure")
	}
	return &pb.Cart{UserId: r.UserId}, nil
}

func (f *quoteFixture) ListRecommendations(_ context.Context, r *pb.ListRecommendationsRequest) (*pb.ListRecommendationsResponse, error) {
	if r.UserId != "viewer" || len(r.ProductIds) != 0 {
		return nil, status.Error(codes.InvalidArgument, "unexpected recommendation input")
	}
	if f.name == "recommendation_error" {
		return nil, status.Error(codes.Unavailable, "synthetic failure")
	}
	return &pb.ListRecommendationsResponse{}, nil
}

func (f *quoteFixture) intercept(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
	if info.FullMethod == pb.ShippingService_GetQuote_FullMethodName {
		f.admitted.Add(1)
		r, ok := req.(*pb.GetQuoteRequest)
		if !ok || r.Address != nil || len(r.Items) != 0 {
			return nil, status.Error(codes.InvalidArgument, "unexpected quote input")
		}
		if f.name == "route_interceptor" {
			return nil, status.Error(codes.Unimplemented, routeUnknown)
		}
		if f.name == "quote_early" {
			return nil, status.Error(codes.Unimplemented, "synthetic unsupported")
		}
	}
	return handler(ctx, req)
}

func (f *quoteFixture) GetQuote(context.Context, *pb.GetQuoteRequest) (*pb.GetQuoteResponse, error) {
	f.handled.Add(1)
	switch f.name {
	case "route_handler":
		return nil, status.Error(codes.Unimplemented, routeUnknown)
	case "quote_handler":
		return nil, status.Error(codes.Unimplemented, "synthetic unsupported")
	case "quote_error":
		return nil, status.Error(codes.Unavailable, "synthetic failure")
	case "quote_echo":
		// The same words can occur inside a remote description instead of a local wrapper.
		return nil, status.Error(codes.Unavailable, "failed to convert currency for shipping cost: synthetic failure")
	}
	return &pb.GetQuoteResponse{CostUsd: &pb.Money{CurrencyCode: "USD", Units: 2}}, nil
}

func (f *quoteFixture) Convert(_ context.Context, r *pb.CurrencyConversionRequest) (*pb.Money, error) {
	if r.ToCode != "USD" || r.From.GetCurrencyCode() != "USD" || r.From.GetUnits() != 2 || r.From.GetNanos() != 0 {
		return nil, status.Error(codes.InvalidArgument, "expected the quoted shipping cost")
	}
	if f.name == "convert_error" {
		return nil, status.Error(codes.Unavailable, "synthetic failure")
	}
	return r.From, nil
}

type quoteRPC struct {
	Method string `json:"method"`
	Status string `json:"status"`
}

type quoteResult struct {
	Case         string     `json:"case"`
	HTTP         int        `json:"http"`
	Warning      bool       `json:"warning"`
	Error        string     `json:"error"`
	RPCs         []quoteRPC `json:"rpcs"`
	QuoteHandled bool       `json:"quote_handled"`
}

// Both hooks run synchronously on the handler's goroutine. Never export the request ID.
type quoteTrace struct {
	row     quoteResult
	id      string
	events  []string
	methods []string
	invalid bool
}

func (*quoteTrace) Levels() []logrus.Level { return logrus.AllLevels }

func (q *quoteTrace) Fire(e *logrus.Entry) error {
	if len(q.events) == 0 {
		q.id, _ = e.Data["http.req.id"].(string)
	}
	if q.id == "" || e.Data["http.req.id"] != q.id || e.Data["session"] != "viewer" ||
		e.Data["http.req.path"] != "/cart" || e.Data["http.req.method"] != http.MethodGet {
		q.invalid = true
	}
	q.events = append(q.events, e.Message)
	level := logrus.DebugLevel
	switch e.Message {
	case "request error":
		level = logrus.ErrorLevel
		q.row.Error = fmt.Sprint(e.Data["error"])
	case "failed to get product recommendations":
		level = logrus.WarnLevel
		q.row.Warning = true
	case "request complete":
		q.row.HTTP, _ = e.Data["http.resp.status"].(int)
	}
	if e.Level != level {
		q.invalid = true
	}
	return nil
}

func (q *quoteTrace) observe(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
	if q.id == "" || ctx.Value(ctxKeyRequestID{}) != q.id {
		q.invalid = true
	}
	err := invoke(ctx, method, req, reply, cc, opts...)
	name := path.Base(method)
	q.methods = append(q.methods, method)
	q.row.RPCs = append(q.row.RPCs, quoteRPC{name, status.Code(err).String()})
	q.events = append(q.events, name)
	return err
}

func (q *quoteTrace) connect(t *testing.T, target string, server *grpc.Server) *grpc.ClientConn {
	t.Helper()
	listener := bufconn.Listen(1 << 16)
	conn, err := grpc.NewClient("passthrough:///"+target, grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithUnaryInterceptor(q.observe),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	if err != nil {
		t.Fatal("cannot configure in-memory cart client")
	}
	go server.Serve(listener)
	return conn
}

func quoteTrial(t *testing.T, name, wantError string, wantRPCs []quoteRPC, hooks ...logrus.Hook) quoteResult {
	t.Helper()
	f := &quoteFixture{name: name}
	server := grpc.NewServer(grpc.UnaryInterceptor(f.intercept))
	pb.RegisterCurrencyServiceServer(server, f)
	pb.RegisterCartServiceServer(server, f)
	pb.RegisterRecommendationServiceServer(server, f)
	pb.RegisterShippingServiceServer(server, f)
	defer server.Stop()
	q := &quoteTrace{row: quoteResult{Case: name}}
	conn := q.connect(t, "quote", server)
	defer conn.Close()
	q.request(t, conn, conn, wantError, wantRPCs, hooks...)

	// Distinguish an unattempted quote from a request stopped before the business method.
	admitted, handled := f.admitted.Load(), f.handled.Load()
	if admitted > 1 || handled > admitted || (admitted == 0) != (name == "cart_error") ||
		(handled == 0) != (name == "cart_error" || name == "quote_early") {
		t.Fatalf("unexpected GetQuote admission or method count in %s", name)
	}
	q.row.QuoteHandled = handled == 1
	return q.row
}

func (q *quoteTrace) request(t *testing.T, conn, shipping *grpc.ClientConn, wantError string, wantRPCs []quoteRPC, hooks ...logrus.Hook) {
	t.Helper()
	fe := frontendServer{currencySvcConn: conn, cartSvcConn: conn, recommendationSvcConn: conn, shippingSvcConn: shipping}
	router := mux.NewRouter()
	router.HandleFunc("/cart", fe.viewCartHandler).Methods(http.MethodGet)
	log := logrus.New()
	log.SetLevel(logrus.DebugLevel)
	log.SetOutput(io.Discard)
	log.AddHook(q)
	for _, hook := range hooks {
		log.AddHook(hook)
	}
	handler := ensureSessionID(&logHandler{log: log, next: router})
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	req := httptest.NewRequest(http.MethodGet, "/cart", nil).WithContext(ctx)
	req.AddCookie(&http.Cookie{Name: cookieSessionID, Value: "viewer"})
	w := httptest.NewRecorder()
	handler.ServeHTTP(w, req)

	want := []string{"request started", "view user cart"}
	for _, rpc := range wantRPCs {
		want = append(want, rpc.Method)
		if rpc.Method == "ListRecommendations" && rpc.Status != "OK" {
			want = append(want, "failed to get product recommendations")
		}
	}
	code := http.StatusOK
	if wantError != "" {
		want = append(want, "request error")
		code = http.StatusInternalServerError
	}
	want = append(want, "request complete")
	body := w.Body.String()
	if q.invalid || !slices.Equal(q.events, want) || !slices.Equal(q.row.RPCs, wantRPCs) ||
		q.row.Error != wantError || q.row.HTTP != code || w.Code != code ||
		!strings.Contains(body, "request-id: "+q.id) || !strings.Contains(body, "</html>") ||
		strings.Contains(body, "Your shopping cart is empty!") != (code == http.StatusOK) {
		t.Fatalf("unexpected cart request, events or response in %s", q.row.Case)
	}
}

func TestCartQuote(t *testing.T) {
	const quote = "failed to get shipping quote: "
	const conversion = "failed to convert currency for shipping cost: "
	const unavailable = "rpc error: code = Unavailable desc = "
	const failure = unavailable + "synthetic failure"
	const unsupported = quote + "rpc error: code = Unimplemented desc = synthetic unsupported"
	var rows []quoteResult
	for _, trial := range []struct {
		name, failed, code, message string
	}{
		{"ok", "", "", ""},
		{"recommendation_error", "ListRecommendations", "Unavailable", ""},
		{"cart_error", "GetCart", "Unavailable", "could not retrieve cart: " + failure},
		{"quote_error", "GetQuote", "Unavailable", quote + failure},
		{"convert_error", "Convert", "Unavailable", quote + conversion + failure},
		{"quote_echo", "GetQuote", "Unavailable", quote + unavailable + conversion + "synthetic failure"},
		{"quote_early", "GetQuote", "Unimplemented", unsupported},
		{"quote_handler", "GetQuote", "Unimplemented", unsupported},
	} {
		var want []quoteRPC
		for _, method := range []string{"GetSupportedCurrencies", "GetCart", "ListRecommendations", "GetQuote", "Convert"} {
			if method != trial.failed {
				want = append(want, quoteRPC{method, "OK"})
				continue
			}
			want = append(want, quoteRPC{method, trial.code})
			if method != "ListRecommendations" {
				break
			}
		}
		rows = append(rows, quoteTrial(t, trial.name, trial.message, want))
	}
	early, inside := rows[len(rows)-2], rows[len(rows)-1]
	if early.Case != "quote_early" || inside.Case != "quote_handler" ||
		early.QuoteHandled || !inside.QuoteHandled || early.HTTP != inside.HTTP ||
		early.Warning != inside.Warning || early.Error != inside.Error || !slices.Equal(early.RPCs, inside.RPCs) {
		t.Fatal("expected identical frontend observations despite different GetQuote entry")
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode synthetic cart observations")
	}
	fmt.Println("CART_QUOTE", string(data))
}

// Deliberately copy the pinned gRPC dispatcher's description in two controls.
// The two wrong peers have no custom unknown-service or stream handler.
var routeUnknown = "unknown service " + pb.ShippingService_ServiceDesc.ServiceName

type quoteRouteResult struct {
	Case        string     `json:"case"`
	Registered  string     `json:"registered"`
	Tap         int32      `json:"tap"`
	Intercepted int32      `json:"intercepted"`
	Handled     int32      `json:"handled"`
	HTTP        int        `json:"http"`
	Warning     bool       `json:"warning"`
	Error       string     `json:"error"`
	RPCs        []quoteRPC `json:"rpcs"`
}

func quoteRouteTrial(t *testing.T, name string, hooks ...logrus.Hook) quoteRouteResult {
	t.Helper()
	f := &quoteFixture{name: "route_" + name}
	q := &quoteTrace{row: quoteResult{Case: name}}

	// All non-quote calls keep their own fixed transport and service set.
	base := grpc.NewServer()
	pb.RegisterCurrencyServiceServer(base, f)
	pb.RegisterCartServiceServer(base, f)
	pb.RegisterRecommendationServiceServer(base, f)
	defer base.Stop()
	conn := q.connect(t, "cart", base)
	defer conn.Close()

	// A stream can reach this peer even if no matching unary service exists.
	var arrivals atomic.Int32
	peer := grpc.NewServer(grpc.UnaryInterceptor(f.intercept),
		grpc.InTapHandle(func(ctx context.Context, info *tap.Info) (context.Context, error) {
			if info.FullMethodName != pb.ShippingService_GetQuote_FullMethodName {
				return ctx, status.Error(codes.InvalidArgument, "unexpected method on quote connection")
			}
			arrivals.Add(1)
			return ctx, nil
		}))
	defer peer.Stop()
	switch name {
	case "payment":
		pb.RegisterPaymentServiceServer(peer, &pb.UnimplementedPaymentServiceServer{})
	case "recommendation":
		pb.RegisterRecommendationServiceServer(peer, &pb.UnimplementedRecommendationServiceServer{})
	case "interceptor", "handler", "ok":
		pb.RegisterShippingServiceServer(peer, f)
	default:
		t.Fatal("unknown route control")
	}
	// Inspect the actual registry independently of the requested trial name.
	registry := peer.GetServiceInfo()
	if len(registry) != 1 {
		t.Fatal("expected exactly one service on the quote connection")
	}
	var registered string
	for service := range registry {
		switch service {
		case pb.PaymentService_ServiceDesc.ServiceName:
			registered = "paymentservice"
		case pb.RecommendationService_ServiceDesc.ServiceName:
			registered = "recommendationservice"
		case pb.ShippingService_ServiceDesc.ServiceName:
			registered = "shippingservice"
		default:
			t.Fatal("unexpected quote peer")
		}
	}
	shipping := q.connect(t, "shippingservice:50051", peer)
	defer shipping.Close()

	methods := []string{
		pb.CurrencyService_GetSupportedCurrencies_FullMethodName,
		pb.CartService_GetCart_FullMethodName,
		pb.RecommendationService_ListRecommendations_FullMethodName,
		pb.ShippingService_GetQuote_FullMethodName,
	}
	failure := "failed to get shipping quote: rpc error: code = Unimplemented desc = " + routeUnknown
	if name == "ok" {
		methods = append(methods, pb.CurrencyService_Convert_FullMethodName)
		failure = ""
	}
	var want []quoteRPC
	for _, method := range methods {
		code := codes.OK
		if failure != "" && method == pb.ShippingService_GetQuote_FullMethodName {
			code = codes.Unimplemented
		}
		want = append(want, quoteRPC{path.Base(method), code.String()})
	}
	q.request(t, conn, shipping, failure, want, hooks...)
	if !slices.Equal(q.methods, methods) || q.row.Warning {
		t.Fatalf("unexpected client methods or warning in %s", name)
	}
	return quoteRouteResult{
		Case: name, Registered: registered, Tap: arrivals.Load(),
		Intercepted: f.admitted.Load(), Handled: f.handled.Load(),
		HTTP: q.row.HTTP, Warning: q.row.Warning, Error: q.row.Error, RPCs: q.row.RPCs,
	}
}

func TestCartQuoteRoute(t *testing.T) {
	var rows []quoteRouteResult
	for _, trial := range []struct {
		name, registered     string
		intercepted, handled int32
	}{
		{"payment", "paymentservice", 0, 0},
		{"recommendation", "recommendationservice", 0, 0},
		{"interceptor", "shippingservice", 1, 0},
		{"handler", "shippingservice", 1, 1},
		{"ok", "shippingservice", 1, 1},
	} {
		row := quoteRouteTrial(t, trial.name)
		if row.Registered != trial.registered || row.Tap != 1 ||
			row.Intercepted != trial.intercepted || row.Handled != trial.handled {
			t.Fatalf("unexpected quote service or dispatch counts in %s", row.Case)
		}
		if len(rows) > 0 && row.Case != "ok" {
			first := rows[0]
			if row.HTTP != first.HTTP || row.Warning != first.Warning ||
				row.Error != first.Error || !slices.Equal(row.RPCs, first.RPCs) {
				t.Fatalf("different client evidence for %s and %s", first.Case, row.Case)
			}
		}
		rows = append(rows, row)
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode synthetic route observations")
	}
	fmt.Println("CART_ROUTE", string(data))
}
