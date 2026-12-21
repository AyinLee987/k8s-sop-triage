// Run the pinned GET /product/{id} handler, middleware and templates against in-memory RPCs.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"github.com/gorilla/mux"
	"github.com/sirupsen/logrus"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
)

type productRouteObservation struct {
	Case        string   `json:"case"`
	Recommended int      `json:"recommended"`
	List        int      `json:"list_recommendations"`
	Calls       int      `json:"get_product"`
	Displayed   int      `json:"displayed"`
	HTTP        int      `json:"http_status"`
	SeedMatches bool     `json:"seed_matches,omitempty"`
	Warning     bool     `json:"recommendation_warning"`
	Order       []string `json:"rpc_order"`
	Failed      []string `json:"observed_failure,omitempty"`
}

type productRouteFixture struct {
	pb.UnimplementedRecommendationServiceServer
	pb.UnimplementedProductCatalogServiceServer
	pb.UnimplementedCartServiceServer
	pb.UnimplementedCurrencyServiceServer
	pb.UnimplementedAdServiceServer
	sku, user, miss string
	ids             []string
	listError       bool
	neutral         bool
	mu              sync.Mutex
	row             productRouteObservation
	request         string
	active, invalid bool
}

// Observe the local client context on every RPC. This makes no claim that
// the remote service receives the HTTP request ID as gRPC metadata.
func (f *productRouteFixture) trace(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
	f.mu.Lock()
	id, _ := ctx.Value(ctxKeyRequestID{}).(string)
	if f.request == "" {
		f.request = id
	}
	if id == "" || id != f.request || ctx.Value(ctxKeySessionID{}) != f.user || f.active {
		f.invalid = true
	}
	f.active = true
	label := path.Base(method)
	if get, ok := req.(*pb.GetProductRequest); ok {
		if get.Id == f.sku {
			label += ":primary"
		} else {
			label += fmt.Sprintf(":detail_%d", slices.Index(f.ids, get.Id)+1)
		}
	}
	f.row.Order = append(f.row.Order, label)
	f.mu.Unlock()
	err := invoke(ctx, method, req, reply, cc, opts...)
	f.mu.Lock()
	if f.neutral && err != nil {
		f.row.Failed = append(f.row.Failed, method+" "+status.Code(err).String())
	}
	f.active = false
	f.mu.Unlock()
	return err
}

func (f *productRouteFixture) GetProduct(_ context.Context, r *pb.GetProductRequest) (*pb.Product, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.row.Calls++
	if f.miss != "" && r.Id == f.miss {
		if f.neutral {
			return nil, status.Error(codes.Unavailable, "upstream unavailable")
		}
		return nil, status.Error(codes.NotFound, "synthetic catalog miss")
	}
	id := r.Id
	if f.row.Case == "duplicate" && id == f.ids[1] {
		// Five distinct recommendations, but the catalog resolves the second
		// lookup to the first item. Leave the frontend and its template intact.
		id = f.ids[0]
	}
	p := &pb.Product{Id: id, Name: "Item " + id, PriceUsd: &pb.Money{CurrencyCode: "USD", Units: 11}}
	if product, ok := productCaptureCatalog[id]; ok {
		p.Name, p.Picture = product.name, "/static/img/products/"+product.image
	}
	return p, nil
}

var productCaptureCatalog = map[string]struct{ name, image string }{
	"OLJCESPC7Z": {"Sunglasses", "sunglasses.jpg"},
	"66VCHSJNUP": {"Tank Top", "tank-top.jpg"},
	"1YMWWN1N4O": {"T-Shirt", "t-shirt.jpg"},
	"L9ECAV7KIM": {"Loafers", "loafers.jpg"},
	"2ZYFJ3GM2N": {"Hair Dryer", "hair-dryer.jpg"},
	"0PUK6V6EV0": {"Candle Holder", "candle-holder.jpg"},
}

func (f *productRouteFixture) ListRecommendations(_ context.Context, r *pb.ListRecommendationsRequest) (*pb.ListRecommendationsResponse, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.row.List++
	f.row.SeedMatches = r.UserId == f.user && slices.Equal(r.ProductIds, []string{f.sku})
	if f.listError {
		if f.neutral {
			return nil, status.Error(codes.Unavailable, "upstream unavailable")
		}
		return nil, status.Error(codes.Unavailable, "synthetic recommendation failure")
	}
	f.row.Recommended = len(f.ids)
	return &pb.ListRecommendationsResponse{ProductIds: f.ids}, nil
}

func (f *productRouteFixture) GetCart(_ context.Context, r *pb.GetCartRequest) (*pb.Cart, error) {
	if r.UserId != f.user {
		return nil, status.Error(codes.InvalidArgument, "wrong session")
	}
	// A cart-derived seed would differ from the product route's seed.
	return &pb.Cart{UserId: r.UserId, Items: []*pb.CartItem{{ProductId: "CARTONLY", Quantity: 2}}}, nil
}

func (*productRouteFixture) GetSupportedCurrencies(context.Context, *pb.Empty) (*pb.GetSupportedCurrenciesResponse, error) {
	return &pb.GetSupportedCurrenciesResponse{CurrencyCodes: []string{"USD"}}, nil
}

func (*productRouteFixture) Convert(_ context.Context, r *pb.CurrencyConversionRequest) (*pb.Money, error) {
	return r.From, nil
}

func (*productRouteFixture) GetAds(context.Context, *pb.AdRequest) (*pb.AdResponse, error) {
	return &pb.AdResponse{Ads: []*pb.Ad{{RedirectUrl: "/cart", Text: "Synthetic ad"}}}, nil
}

func productLogger(logs *bytes.Buffer, capture bool) *logrus.Logger {
	log := logrus.New()
	log.SetOutput(logs)
	if capture {
		// Match the pinned frontend's main.go, including debug-level start,
		// handler entry and completion events from the same request.
		log.SetLevel(logrus.DebugLevel)
		log.SetFormatter(&logrus.JSONFormatter{
			FieldMap: logrus.FieldMap{
				logrus.FieldKeyTime:  "timestamp",
				logrus.FieldKeyLevel: "severity",
				logrus.FieldKeyMsg:   "message",
			},
			TimestampFormat: time.RFC3339Nano,
		})
	}
	return log
}

func productRouteTrial(t *testing.T, name string, count, failAt int, captureDir, user string) productRouteObservation {
	t.Helper()
	f := &productRouteFixture{
		// Keep the URL and cookie identical within each success/failure comparison.
		sku:       "SKU",
		user:      user,
		ids:       []string{"K7", "B2", "U4", "A9", "X8"}[:count],
		row:       productRouteObservation{Case: name},
		listError: name == "recommendation_error" || name == "another_list",
		neutral:   t.Name() == "TestProductBoundary",
	}
	if captureDir != "" {
		f.sku = "OLJCESPC7Z"
		f.ids = []string{"66VCHSJNUP", "1YMWWN1N4O", "L9ECAV7KIM", "2ZYFJ3GM2N", "0PUK6V6EV0"}[:count]
	}
	primaryError := name == "primary_error"
	if primaryError {
		f.miss = f.sku
	} else if failAt > 0 {
		f.miss = f.ids[failAt-1]
	}

	listener := bufconn.Listen(1 << 16)
	server := grpc.NewServer()
	pb.RegisterProductCatalogServiceServer(server, f)
	pb.RegisterCurrencyServiceServer(server, f)
	pb.RegisterCartServiceServer(server, f)
	pb.RegisterRecommendationServiceServer(server, f)
	pb.RegisterAdServiceServer(server, f)
	go server.Serve(listener)
	defer server.Stop()
	conn, err := grpc.NewClient("passthrough:///route", grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithUnaryInterceptor(f.trace),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	fe := frontendServer{productCatalogSvcConn: conn, cartSvcConn: conn, currencySvcConn: conn, recommendationSvcConn: conn, adSvcConn: conn}
	router := mux.NewRouter()
	router.HandleFunc("/product/{id}", fe.productHandler).Methods(http.MethodGet)
	var logs bytes.Buffer
	log := productLogger(&logs, captureDir != "")
	handler := ensureSessionID(&logHandler{log: log, next: router})
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	req := httptest.NewRequest(http.MethodGet, "/product/"+f.sku, nil).WithContext(ctx)
	req.AddCookie(&http.Cookie{Name: cookieSessionID, Value: f.user})
	w := httptest.NewRecorder()
	handler.ServeHTTP(w, req)

	f.mu.Lock()
	defer f.mu.Unlock()
	body := w.Body.String()
	links := regexp.MustCompile(`href="/product/([^"]+)"`).FindAllStringSubmatch(body, -1)
	f.row.HTTP, f.row.Displayed = w.Code, len(links)
	f.row.Warning = strings.Contains(logs.String(), "failed to get product recommendations")
	if f.invalid || f.active || f.request == "" || !strings.Contains(body, "request-id: "+f.request) ||
		!strings.Contains(body, "session-id: "+f.user) || !strings.Contains(body, "</html>") {
		t.Fatalf("unlinked RPC or incomplete template in %s", name)
	}
	expected := []string{"GetProduct:primary"}
	httpCode, list, details, displayed := http.StatusOK, 1, count, min(count, 4)
	if primaryError {
		httpCode, list, details, displayed = http.StatusInternalServerError, 0, 0, 0
	} else {
		expected = append(expected, "GetSupportedCurrencies", "GetCart", "Convert", "ListRecommendations")
		if failAt > 0 {
			details, displayed = failAt, 0
		}
		for i := 1; i <= details; i++ {
			expected = append(expected, fmt.Sprintf("GetProduct:detail_%d", i))
		}
		expected = append(expected, "GetAds")
	}
	if f.row.HTTP != httpCode || f.row.Calls != 1+details || f.row.List != list || f.row.SeedMatches != (list == 1) ||
		f.row.Recommended != count || !slices.Equal(expected, f.row.Order) || len(links) != displayed ||
		strings.Contains(body, `name="product_id" value="`+f.sku+`"`) != !primaryError ||
		strings.Contains(body, `<section class="recommendations">`) != (displayed > 0) ||
		f.row.Warning != (f.listError || failAt > 0) {
		t.Fatalf("unexpected product route %+v", f.row)
	}
	for i, link := range links {
		want := f.ids[i]
		if name == "duplicate" && i == 1 {
			want = f.ids[0]
		}
		if link[1] != want {
			t.Fatal("rendered recommendation order changed")
		}
	}
	if captureDir != "" {
		writeProductCapture(t, captureDir, name+".html", w.Body.Bytes())
		writeProductCapture(t, captureDir, name+".jsonl", logs.Bytes())
	}
	return f.row
}

func productRouteTrials(t *testing.T, captureDir, user string) []productRouteObservation {
	t.Helper()
	if isPackagingServiceConfigured() {
		t.Fatal("optional HTTP dependency must be disabled")
	}
	var rows []productRouteObservation
	for _, tc := range []struct {
		name          string
		count, failAt int
	}{
		{"zero", 0, 0}, {"one", 1, 0}, {"five", 5, 0},
		{"recommendation_error", 0, 0}, {"detail_3_error", 5, 3},
		{"detail_5_error", 5, 5}, {"primary_error", 0, 0},
	} {
		rows = append(rows, productRouteTrial(t, tc.name, tc.count, tc.failAt, captureDir, user))
	}
	return rows
}

func TestProductRoute(t *testing.T) {
	rows := productRouteTrials(t, "", "viewer")
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Println("PRODUCT_ROUTE", string(data))
}

func writeProductCapture(t *testing.T, dir, name string, data []byte) {
	t.Helper()
	file, err := os.OpenFile(filepath.Join(dir, name), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		t.Fatal(err)
	}
	_, err = file.Write(data)
	closeErr := file.Close()
	if err != nil {
		t.Fatal(err)
	}
	if closeErr != nil {
		t.Fatal(closeErr)
	}
}

const productCaptureSession = "b05e0001-1234-4000-a222-000000000000"

// Only run in a disposable frontend copy. Raw HTML and logs are local inputs,
// not part of the deterministic TestProductRoute audit output.
func captureProductBatch(t *testing.T, dir, user string) int {
	t.Helper()
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	rows := productRouteTrials(t, dir, user)
	rows = append(rows, productRouteTrial(t, "duplicate", 5, 0, dir, user))
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal(err)
	}
	writeProductCapture(t, dir, "index.json", data)
	return len(rows)
}

func TestProductCapture(t *testing.T) {
	fmt.Println("PRODUCT_CAPTURE", captureProductBatch(t, "product-capture", productCaptureSession))
}

// Use indistinguishable upstream errors. The pinned frontend alone adds any context.
func TestProductBoundary(t *testing.T) {
	if isPackagingServiceConfigured() {
		t.Fatal("optional HTTP dependency must be disabled")
	}
	const dir = "product-capture"
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	rows := []productRouteObservation{
		productRouteTrial(t, "detail_3_error", 5, 3, dir, productCaptureSession),
		productRouteTrial(t, "recommendation_error", 0, 0, dir, productCaptureSession),
		productRouteTrial(t, "detail_5_error", 5, 5, dir, productCaptureSession),
		productRouteTrial(t, "another_list", 0, 0, dir, productCaptureSession),
	}
	for _, row := range rows {
		if len(row.Failed) != 1 {
			t.Fatal("expected one failed client RPC")
		}
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal(err)
	}
	writeProductCapture(t, dir, "index.json", data)
	fmt.Println("PRODUCT_CAPTURE", len(rows))
}

func TestProductRecovery(t *testing.T) {
	const dir = "product-recovery"
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	windows := make(map[string]map[string]int64)
	total := 0
	for _, batch := range []struct{ phase, user string }{
		{"before", productCaptureSession},
		{"after", "b05e0001-1234-4000-a222-000000000001"},
	} {
		start := time.Now().UnixNano()
		total += captureProductBatch(t, filepath.Join(dir, batch.phase), batch.user)
		// An event can share the last clock tick with the batch return. Wait
		// for a strictly later tick before closing this half-open interval.
		last := time.Now().UnixNano()
		stop := time.Now().UnixNano()
		for stop == last {
			time.Sleep(time.Millisecond)
			stop = time.Now().UnixNano()
		}
		if stop < last || stop <= start {
			t.Fatal("clock moved backwards during product capture")
		}
		windows[batch.phase] = map[string]int64{"start_ns": start, "stop_ns": stop}
	}
	if windows["before"]["stop_ns"] > windows["after"]["start_ns"] {
		t.Fatal("overlapping product captures")
	}
	data, err := json.Marshal(windows)
	if err != nil {
		t.Fatal(err)
	}
	writeProductCapture(t, dir, "windows.json", data)
	fmt.Println("PRODUCT_RECOVERY", total)
}
