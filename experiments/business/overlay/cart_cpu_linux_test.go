//go:build linux

// Separate Unix-socket frontend and backend processes for a local CPU experiment.
package main

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path"
	"slices"
	"testing"
	"time"

	pb "github.com/GoogleCloudPlatform/microservices-demo/src/frontend/genproto"
	"github.com/gorilla/mux"
	"github.com/sirupsen/logrus"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
)

func cpuReady(t *testing.T) {
	t.Helper()
	fmt.Println("READY", os.Getpid())
	line, err := bufio.NewReader(os.Stdin).ReadString('\n')
	if err != nil || line != "stop\n" {
		t.Fatal("lost lab controller")
	}
}

func TestCartCPUPeer(t *testing.T) {
	f := &quoteFixture{}
	server := grpc.NewServer(grpc.UnaryInterceptor(f.intercept))
	pb.RegisterCurrencyServiceServer(server, f)
	pb.RegisterCartServiceServer(server, f)
	pb.RegisterRecommendationServiceServer(server, f)
	pb.RegisterShippingServiceServer(server, f)
	lis, err := net.Listen("unix", "peer.sock")
	if err != nil {
		t.Fatal(err)
	}
	go server.Serve(lis)
	cpuReady(t)
	server.GracefulStop()
	if f.handled.Load() != 25 || f.admitted.Load() != 25 {
		t.Fatal("unexpected number of quote requests")
	}
}

type cpuTraceKey struct{}

func cpuObserve(ctx context.Context, method string, r, reply any, cc *grpc.ClientConn, next grpc.UnaryInvoker, opts ...grpc.CallOption) error {
	calls := ctx.Value(cpuTraceKey{}).(*[]string)
	err := next(ctx, method, r, reply, cc, opts...)
	if err == nil {
		*calls = append(*calls, path.Base(method))
	}
	return err
}

func TestCartCPUFrontend(t *testing.T) {
	conn, err := grpc.NewClient("passthrough:///peer",
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithUnaryInterceptor(cpuObserve),
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) {
			return new(net.Dialer).DialContext(ctx, "unix", "peer.sock")
		}))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	fe := frontendServer{currencySvcConn: conn, cartSvcConn: conn, recommendationSvcConn: conn, shippingSvcConn: conn}
	router := mux.NewRouter()
	router.HandleFunc("/cart", fe.viewCartHandler).Methods(http.MethodGet)
	log := logrus.New()
	log.SetLevel(logrus.InfoLevel)
	log.SetOutput(io.Discard)
	handler := ensureSessionID(&logHandler{log: log, next: router})
	want := []string{"GetSupportedCurrencies", "GetCart", "ListRecommendations", "GetQuote", "Convert"}
	handle := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var calls []string
		handler.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), cpuTraceKey{}, &calls)))
		if !slices.Equal(calls, want) {
			t.Error("incomplete synthetic RPC sequence")
		}
	})
	server := &http.Server{Handler: handle, ReadHeaderTimeout: 3 * time.Second}
	lis, err := net.Listen("unix", "cart.sock")
	if err != nil {
		t.Fatal(err)
	}
	go server.Serve(lis)
	cpuReady(t)
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	if err := server.Shutdown(ctx); err != nil {
		t.Fatal(err)
	}
}
