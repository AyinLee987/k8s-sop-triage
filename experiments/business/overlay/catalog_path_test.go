// Exercise the real frontendServer.getRecommendations in the pinned frontend module.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"slices"
	"sync"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
)

type catalogObservation struct {
	Recommended int `json:"recommended"`
	FailAt      int `json:"fail_at,omitempty"`
	List        int `json:"list_recommendations"`
	Calls       int `json:"get_product"`
	Returned    int `json:"returned"`
	Peak        int `json:"peak_in_flight"`
}

type catalogFixture struct {
	pb.UnimplementedRecommendationServiceServer
	pb.UnimplementedProductCatalogServiceServer
	mu        sync.Mutex
	row       catalogObservation
	ids, seen []string
	active    int
}

func (f *catalogFixture) ListRecommendations(_ context.Context, req *pb.ListRecommendationsRequest) (*pb.ListRecommendationsResponse, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.row.List++
	if f.row.Calls != 0 || req.UserId != "synthetic" || !slices.Equal(req.ProductIds, []string{"seed"}) {
		return nil, status.Error(codes.InvalidArgument, "unexpected recommendation request or order")
	}
	return &pb.ListRecommendationsResponse{ProductIds: f.ids}, nil
}

func (f *catalogFixture) GetProduct(_ context.Context, req *pb.GetProductRequest) (*pb.Product, error) {
	f.mu.Lock()
	f.seen = append(f.seen, req.Id)
	f.row.Calls++
	f.active++
	f.row.Peak = max(f.row.Peak, f.active)
	fail := f.row.Calls == f.row.FailAt
	f.mu.Unlock()
	defer func() {
		f.mu.Lock()
		f.active--
		f.mu.Unlock()
	}()
	// Let concurrent calls overlap, without using elapsed time to infer concurrency.
	time.Sleep(5 * time.Millisecond)
	if fail {
		return nil, status.Error(codes.NotFound, "synthetic catalog miss")
	}
	return &pb.Product{Id: req.Id}, nil
}

func catalogTrial(t *testing.T, ids []string, failAt int) catalogObservation {
	t.Helper()
	f := &catalogFixture{ids: ids, row: catalogObservation{Recommended: len(ids), FailAt: failAt}}
	listener := bufconn.Listen(1 << 16)
	server := grpc.NewServer()
	pb.RegisterRecommendationServiceServer(server, f)
	pb.RegisterProductCatalogServiceServer(server, f)
	go server.Serve(listener)
	defer server.Stop()
	conn, err := grpc.NewClient("passthrough:///catalog", grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return listener.DialContext(ctx) }))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	fe := frontendServer{recommendationSvcConn: conn, productCatalogSvcConn: conn}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	products, err := fe.getRecommendations(ctx, "synthetic", []string{"seed"})
	f.mu.Lock()
	defer f.mu.Unlock()
	f.row.Returned = len(products)
	calls, display := len(ids), min(len(ids), 4)
	if failAt != 0 {
		calls, display = failAt, 0
	}
	if (err != nil) != (failAt != 0) || f.row.Returned != display || f.row.List != 1 ||
		!slices.Equal(f.seen, ids[:calls]) || f.row.Peak != min(1, calls) || f.active != 0 {
		t.Fatalf("unexpected recommendation path %+v error=%v", f.row, err)
	}
	for i, p := range products {
		if p.GetId() != ids[i] {
			t.Fatal("changed product order")
		}
	}
	return f.row
}

func TestCatalogPath(t *testing.T) {
	ids := []string{"K7", "B2", "U4", "A9", "X8", "C3"}
	var rows []catalogObservation
	for _, n := range []int{0, 1, 4, 5, 6} {
		rows = append(rows, catalogTrial(t, ids[:n], 0))
	}
	for _, failAt := range []int{3, 5} {
		rows = append(rows, catalogTrial(t, ids, failAt))
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Println("CATALOG_PATH", string(data))
}
