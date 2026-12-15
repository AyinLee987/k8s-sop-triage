//go:build go1.25

// One virtual clock for the actual product handler, bufconn RPCs and template.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"regexp"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"github.com/gorilla/mux"
	"github.com/sirupsen/logrus"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/test/bufconn"
)

type waitPlan struct {
	name                string
	list, detail, write time.Duration
}

type waitResult struct {
	Case      string  `json:"case"`
	HTTP      int     `json:"http_status"`
	Displayed int     `json:"displayed"`
	Request   int64   `json:"request_ms"`
	Total     int64   `json:"marker_to_complete_ms"`
	List      int64   `json:"marker_to_list_reply_ms"`
	Details   int64   `json:"list_reply_to_last_detail_ms"`
	Tail      int64   `json:"last_detail_to_complete_ms"`
	Calls     []int64 `json:"detail_rpc_ms"`
}

// Keep both log events in memory. Only durations leave the test.
type waitLogs struct {
	marker, end time.Time
	ids         []string
	ms          int64
	id          string
}

func (*waitLogs) Levels() []logrus.Level { return []logrus.Level{logrus.DebugLevel} }
func (c *waitLogs) Fire(e *logrus.Entry) error {
	switch e.Message {
	case "synthetic result list":
		c.marker = e.Time
		c.ids = slices.Clone(e.Data["product_ids"].([]string))
	case "request complete":
		c.end = e.Time
		c.ms = e.Data["http.resp.took_ms"].(int64)
		c.id = e.Data["http.req.id"].(string)
	}
	return nil
}

// Gate the first actual template write, after the handler has fetched its ad.
type waitWriter struct {
	http.ResponseWriter
	first time.Time
	delay time.Duration
}

func (w *waitWriter) Write(p []byte) (int, error) {
	if w.first.IsZero() {
		w.first = time.Now()
		time.Sleep(w.delay)
	}
	return w.ResponseWriter.Write(p)
}

func waitTrial(t *testing.T, plan waitPlan) waitResult {
	t.Helper()
	f := &productRouteFixture{sku: "SKU", user: "viewer", ids: []string{"K7", "B2", "U4", "A9", "X8"}}
	var logs waitLogs
	logger := logrus.New()
	logger.SetOutput(io.Discard)
	logger.SetLevel(logrus.DebugLevel)
	logger.AddHook(&logs)
	var listReply, lastDetail time.Time
	var calls []int64
	// The marker represents a synthetic result-list log. It is emitted after
	// the fake dependency has selected its IDs, before gRPC can send its reply.
	serverTrace := func(ctx context.Context, req any, _ *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
		reply, err := handler(ctx, req)
		if err == nil {
			switch r := req.(type) {
			case *pb.ListRecommendationsRequest:
				ids := reply.(*pb.ListRecommendationsResponse).GetProductIds()
				logger.WithField("product_ids", ids).Debug("synthetic result list")
				time.Sleep(plan.list)
			case *pb.GetProductRequest:
				if r.Id != f.sku {
					time.Sleep(plan.detail)
				}
			}
		}
		return reply, err
	}
	// Observe completion at the frontend client, independently of injected waits.
	clientTrace := func(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
		start := time.Now()
		err := invoke(ctx, method, req, reply, cc, opts...)
		if err != nil {
			return err
		}
		switch r := req.(type) {
		case *pb.ListRecommendationsRequest:
			listReply = time.Now()
		case *pb.GetProductRequest:
			if r.Id != f.sku {
				lastDetail = time.Now()
				calls = append(calls, lastDetail.Sub(start).Milliseconds())
			}
		}
		return nil
	}
	listener := bufconn.Listen(1 << 16)
	server := grpc.NewServer(grpc.UnaryInterceptor(serverTrace))
	pb.RegisterProductCatalogServiceServer(server, f)
	pb.RegisterCurrencyServiceServer(server, f)
	pb.RegisterCartServiceServer(server, f)
	pb.RegisterRecommendationServiceServer(server, f)
	pb.RegisterAdServiceServer(server, f)
	go server.Serve(listener)
	defer server.Stop()
	conn, err := grpc.NewClient("passthrough:///route", grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithChainUnaryInterceptor(f.trace, clientTrace),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	fe := frontendServer{productCatalogSvcConn: conn, cartSvcConn: conn, currencySvcConn: conn, recommendationSvcConn: conn, adSvcConn: conn}
	router := mux.NewRouter()
	router.HandleFunc("/product/{id}", fe.productHandler).Methods(http.MethodGet)
	handler := ensureSessionID(&logHandler{log: logger, next: router})
	req := httptest.NewRequest(http.MethodGet, "/product/"+f.sku, nil)
	req.AddCookie(&http.Cookie{Name: cookieSessionID, Value: f.user})
	rec := httptest.NewRecorder()
	writer := &waitWriter{ResponseWriter: rec, delay: plan.write}
	handler.ServeHTTP(writer, req)

	order := []string{"GetProduct:primary", "GetSupportedCurrencies", "GetCart", "Convert", "ListRecommendations",
		"GetProduct:detail_1", "GetProduct:detail_2", "GetProduct:detail_3", "GetProduct:detail_4", "GetProduct:detail_5", "GetAds"}
	body := rec.Body.String()
	links := regexp.MustCompile(`href="/product/([^"]+)"`).FindAllStringSubmatch(body, -1)
	if f.invalid || f.active || f.request == "" || f.request != logs.id || !f.row.SeedMatches || !slices.Equal(logs.ids, f.ids) ||
		f.row.List != 1 || f.row.Calls != 6 || !slices.Equal(order, f.row.Order) || len(calls) != 5 ||
		rec.Code != http.StatusOK || len(links) != 4 || !strings.Contains(body, "</html>") ||
		!strings.Contains(body, "request-id: "+f.request) || !strings.Contains(body, "session-id: "+f.user) {
		t.Fatalf("%s: product route, request linkage or RPC sequence changed", plan.name)
	}
	for i, link := range links {
		if link[1] != f.ids[i] {
			t.Fatal("unexpected product order")
		}
	}
	for _, call := range calls {
		if call != plan.detail.Milliseconds() {
			t.Fatal("unexpected detail latency")
		}
	}
	if logs.marker.IsZero() || listReply.Sub(logs.marker) != plan.list || lastDetail.Sub(listReply) != 5*plan.detail ||
		!writer.first.Equal(lastDetail) || logs.end.Sub(writer.first) != plan.write ||
		logs.ms != logs.end.Sub(logs.marker).Milliseconds() {
		t.Fatalf("%s: unexpected phase timestamps", plan.name)
	}
	return waitResult{
		Case: plan.name, HTTP: rec.Code, Displayed: len(links), Request: logs.ms,
		Total: logs.end.Sub(logs.marker).Milliseconds(), List: listReply.Sub(logs.marker).Milliseconds(),
		Details: lastDetail.Sub(listReply).Milliseconds(), Tail: logs.end.Sub(lastDetail).Milliseconds(),
		Calls: calls,
	}
}

func TestRecommendationWait(t *testing.T) {
	if isPackagingServiceConfigured() {
		t.Fatal("optional HTTP dependency must be disabled")
	}
	var rows []waitResult
	synctest.Test(t, func(t *testing.T) {
		for _, plan := range []waitPlan{
			{name: "control"},
			{name: "list_reply", list: time.Second},
			{name: "five_details", detail: time.Second / 5},
			{name: "first_write", write: time.Second},
		} {
			rows = append(rows, waitTrial(t, plan))
		}
	})
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Println("RECOMMENDATION_WAIT", string(data))
}
