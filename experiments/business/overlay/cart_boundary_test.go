// Drive the pinned POST /cart handler over process-local gRPC connections.
// The store is a synthetic counter. No Redis or production cart code runs here.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"github.com/gorilla/mux"
	"github.com/sirupsen/logrus"
	"google.golang.org/grpc"
	"google.golang.org/grpc/balancer"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/resolver"
	"google.golang.org/grpc/resolver/manual"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
)

type cartObservation struct {
	Case      string `json:"case"`
	HTTP      int    `json:"http"`
	Catalog   string `json:"catalog"`
	Cart      string `json:"cart"`
	Addresses int    `json:"addresses"`
	Dialed    bool   `json:"dialed"`
	Admitted  bool   `json:"admitted"`
	Handled   bool   `json:"handled"`
	Units     int    `json:"units"`
}

type cartFixture struct {
	pb.UnimplementedProductCatalogServiceServer
	pb.UnimplementedCartServiceServer
	name                                 string
	mu                                   sync.Mutex
	lookups, admissions, handlers, units int
	dialed                               bool
	// The HTTP handler invokes its two unary clients synchronously.
	catalog, cart string
}

func (f *cartFixture) GetProduct(_ context.Context, req *pb.GetProductRequest) (*pb.Product, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.lookups++
	if req.GetId() != "SKU" {
		return nil, status.Error(codes.InvalidArgument, "unexpected product")
	}
	if f.name == "catalog_error" {
		return nil, status.Error(codes.Unavailable, "synthetic catalog failure")
	}
	// A distinct ID proves that the frontend forwards the catalog response.
	return &pb.Product{Id: "resolved"}, nil
}

func (f *cartFixture) admit(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
	if info.FullMethod == pb.CartService_AddItem_FullMethodName {
		f.mu.Lock()
		f.admissions++
		f.mu.Unlock()
		if f.name == "intercepted" {
			return nil, status.Error(codes.Unavailable, "synthetic interceptor failure")
		}
	}
	return handler(ctx, req)
}

func (f *cartFixture) AddItem(_ context.Context, req *pb.AddItemRequest) (*pb.Empty, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.handlers++
	if f.name == "before_write" {
		return nil, status.Error(codes.Unavailable, "synthetic failure before write")
	}
	f.units += int(req.GetItem().GetQuantity())
	if f.name == "after_write" {
		return nil, status.Error(codes.Unavailable, "synthetic failure after write")
	}
	return &pb.Empty{}, nil
}

// Observe the actual client statuses even if no server ever sees AddItem.
func (f *cartFixture) observe(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoke grpc.UnaryInvoker, opts ...grpc.CallOption) error {
	switch method {
	case pb.ProductCatalogService_GetProduct_FullMethodName:
		if f.catalog == "none" && f.cart == "none" {
			err := invoke(ctx, method, req, reply, cc, opts...)
			f.catalog = status.Code(err).String()
			return err
		}
	case pb.CartService_AddItem_FullMethodName:
		add := req.(*pb.AddItemRequest)
		if f.catalog == "OK" && f.cart == "none" && add.GetUserId() == "viewer" &&
			add.GetItem().GetProductId() == "resolved" && add.GetItem().GetQuantity() == 2 {
			err := invoke(ctx, method, req, reply, cc, opts...)
			f.cart = status.Code(err).String()
			return err
		}
	}
	f.cart = "invalid"
	return status.Error(codes.InvalidArgument, "unexpected RPC or order")
}

func cartBoundaryTrial(t *testing.T, name string) cartObservation {
	t.Helper()
	f := &cartFixture{name: name, catalog: "none", cart: "none"}
	listener := bufconn.Listen(1 << 16)
	server := grpc.NewServer(grpc.UnaryInterceptor(f.admit))
	pb.RegisterProductCatalogServiceServer(server, f)
	pb.RegisterCartServiceServer(server, f)
	go server.Serve(listener)
	defer server.Stop()

	catalog, err := grpc.NewClient("passthrough:///catalog", grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithUnaryInterceptor(f.observe),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	if err != nil {
		t.Fatal("cannot configure catalog client")
	}
	defer catalog.Close()

	// A lazy client never starts its resolver when the catalog lookup fails.
	// Otherwise wait for gRPC's acknowledgement of the exact state supplied.
	state := resolver.State{Addresses: []resolver.Address{{Addr: "cart"}}}
	if name == "empty_resolver" {
		state.Addresses = []resolver.Address{}
	}
	ack := make(chan error, 1)
	r := manual.NewBuilderWithScheme("localcart")
	r.InitialState(state)
	r.UpdateStateCallback = func(err error) { ack <- err }
	cart, err := grpc.NewClient("localcart:///cart", grpc.WithResolvers(r), grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithUnaryInterceptor(f.observe),
		grpc.WithContextDialer(func(ctx context.Context, addr string) (net.Conn, error) {
			f.mu.Lock()
			f.dialed = true
			f.mu.Unlock()
			if name == "dial_failed" || len(state.Addresses) == 0 || addr != state.Addresses[0].Addr {
				return nil, errors.New("synthetic dial failure")
			}
			return listener.DialContext(ctx)
		}))
	if err != nil {
		t.Fatal("cannot configure cart client")
	}
	defer cart.Close()

	fe := frontendServer{productCatalogSvcConn: catalog, cartSvcConn: cart}
	router := mux.NewRouter()
	router.HandleFunc(baseUrl+"/cart", fe.addToCartHandler).Methods(http.MethodPost)
	log := logrus.New()
	log.SetOutput(io.Discard)
	handler := ensureSessionID(&logHandler{log: log, next: router})
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	req := httptest.NewRequest(http.MethodPost, baseUrl+"/cart", strings.NewReader("product_id=SKU&quantity=2")).WithContext(ctx)
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.AddCookie(&http.Cookie{Name: cookieSessionID, Value: "viewer"})
	w := httptest.NewRecorder()
	handler.ServeHTTP(w, req)

	if f.cart != "none" {
		select {
		case err := <-ack:
			if len(state.Addresses) == 0 && !errors.Is(err, balancer.ErrBadResolverState) || len(state.Addresses) > 0 && err != nil {
				t.Fatalf("unexpected resolver acknowledgement in %s", name)
			}
		case <-ctx.Done():
			t.Fatalf("no resolver acknowledgement in %s", name)
		}
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	row := cartObservation{Case: name, HTTP: w.Code, Catalog: f.catalog, Cart: f.cart, Addresses: len(state.Addresses),
		Dialed: f.dialed, Admitted: f.admissions > 0, Handled: f.handlers > 0, Units: f.units}
	if f.lookups != 1 || f.admissions > 1 || f.handlers > f.admissions ||
		row.Catalog != "OK" && row.Catalog != "Unavailable" ||
		row.Cart != "OK" && row.Cart != "Unavailable" && row.Cart != "none" ||
		(row.Cart == "none") != (row.Catalog == "Unavailable") ||
		(row.Cart == "OK" && (w.Code != http.StatusFound || w.Header().Get("Location") != baseUrl+"/cart")) ||
		(row.Cart != "OK" && w.Code != http.StatusInternalServerError) {
		t.Fatalf("unexpected cart boundary in %s", name)
	}
	return row
}

func TestCartBoundary(t *testing.T) {
	var rows []cartObservation
	for _, name := range []string{"catalog_error", "empty_resolver", "dial_failed", "intercepted", "before_write", "after_write", "success"} {
		rows = append(rows, cartBoundaryTrial(t, name))
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode cart boundary observations")
	}
	fmt.Println("CART_BOUNDARY=" + string(data))
}
