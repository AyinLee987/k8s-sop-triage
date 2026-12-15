package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
)

const (
	testJourneySession = "b05e0001-cafe-4aaa-8abc-0123456789ab"
	testJourneyParent  = "00-0123456789abcdef0123456789abcdef-fedcba9876543210-01"
	// Independent SHA-256 vectors over the binary IDs.
	testJourneyDigest = "25f653953be1980a6e0b5663b0c0b2e7bbc355a4afea6e282841086470f16569"
)

func journeyTestRequest(session any) *http.Request {
	r := httptest.NewRequest(http.MethodPost, "/cart", nil)
	r.Header.Set("traceparent", testJourneyParent)
	if session != nil {
		r = r.WithContext(context.WithValue(r.Context(), ctxKeySessionID{}, session))
	}
	return r
}

func TestJourneyOperationNoCollector(t *testing.T) {
	r := journeyTestRequest(testJourneySession)
	if journeyOperation(r) != testJourneyDigest {
		t.Fatal("missing operation without an active span")
	}
	r.Header.Set("traceparent", testJourneyParent[:51]+"1-01")
	if journeyOperation(r) != "24203ec40d64aa5e1ca150e5d1a5745b86baac40c1386456e97d18e1dd4971e0" {
		t.Fatal("different client operations on one trace were merged")
	}
}

func TestJourneyOperationRedirect(t *testing.T) {
	provider := sdktrace.NewTracerProvider()
	defer provider.Shutdown(context.Background())
	for name, tp := range map[string]trace.TracerProvider{"noop": noop.NewTracerProvider(), "sdk": provider} {
		t.Run(name, func(t *testing.T) {
			var spans []trace.SpanID
			target := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if journeyOperation(r) != testJourneyDigest {
					t.Fatal("client parent lost in frontend middleware")
				}
				spans = append(spans, trace.SpanContextFromContext(r.Context()).SpanID())
				if r.Method == http.MethodPost {
					w.Header().Set("Location", "/cart")
					w.WriteHeader(http.StatusFound)
				}
			})
			handler := otelhttp.NewHandler(ensureSessionID(target), "frontend",
				otelhttp.WithTracerProvider(tp), otelhttp.WithPropagators(propagation.TraceContext{}))
			for _, method := range []string{http.MethodPost, http.MethodGet} {
				r := httptest.NewRequest(method, "/cart", nil)
				r.AddCookie(&http.Cookie{Name: cookieSessionID, Value: testJourneySession})
				r.Header.Set("traceparent", testJourneyParent)
				handler.ServeHTTP(httptest.NewRecorder(), r)
			}
			if len(spans) != 2 || (name == "sdk" && (spans[0] == spans[1] || !spans[0].IsValid() || !spans[1].IsValid())) {
				t.Fatal("expected distinct server spans for the two SDK requests")
			}
		})
	}
}

func TestJourneyOperationSession(t *testing.T) {
	for _, session := range []any{
		nil, []byte(testJourneySession), "", testJourneySession + " ", strings.ToUpper(testJourneySession),
		"a" + testJourneySession[1:], strings.Replace(testJourneySession, "-4", "-5", 1),
		strings.Replace(testJourneySession, "-8", "-7", 1), testJourneySession[:35],
	} {
		r := journeyTestRequest(session)
		r.AddCookie(&http.Cookie{Name: cookieSessionID, Value: testJourneySession})
		if journeyOperation(r) != "" {
			t.Fatal("invalid context session accepted")
		}
	}
	if journeyOperation(nil) != "" {
		t.Fatal("nil request accepted")
	}
}

func TestJourneyOperationHeaders(t *testing.T) {
	p := testJourneyParent
	for _, headers := range [][]string{
		nil, {}, {""}, {p, p}, {p, ""}, {p + "," + p}, {" " + p}, {p + "\n"},
		{strings.ToUpper(p)}, {"01" + p[2:]}, {p[:53] + "00"}, {p[:53] + "03"}, {p + "-ff"},
		{p[:35] + p[36:37] + "-" + p[37:]}, {p[:3] + strings.Repeat("0", 32) + p[35:]},
		{p[:36] + strings.Repeat("0", 16) + p[52:]}, {p[:51] + "g" + p[52:]},
	} {
		r := journeyTestRequest(testJourneySession)
		// Simulate a valid span in the context even when the header is bad.
		r = r.WithContext(propagation.TraceContext{}.Extract(r.Context(), propagation.HeaderCarrier(r.Header)))
		r.Header["Traceparent"] = headers
		if journeyOperation(r) != "" {
			t.Fatal("malformed header fell back to the active span")
		}
	}
	r := journeyTestRequest(testJourneySession)
	r.Header["traceparent"] = []string{p}
	if journeyOperation(r) != "" {
		t.Fatal("duplicate header under alternate casing accepted")
	}
	r.Header = nil
	if journeyOperation(r) != "" {
		t.Fatal("missing traceparent accepted")
	}
}

func TestJourneyOperationContext(t *testing.T) {
	r := journeyTestRequest(testJourneySession)
	tid, _ := trace.TraceIDFromHex(testJourneyParent[3:35])
	sid := trace.SpanID{1}
	local := trace.NewSpanContext(trace.SpanContextConfig{TraceID: tid, SpanID: sid})
	if journeyOperation(r.WithContext(trace.ContextWithSpanContext(r.Context(), local))) != testJourneyDigest {
		t.Fatal("server span ID used as the incoming parent")
	}
	for _, sc := range []trace.SpanContext{
		local.WithTraceID(trace.TraceID{1}), local.WithTraceID(trace.TraceID{1}).WithRemote(true),
		local.WithSpanID(trace.SpanID{}), local.WithTraceID(trace.TraceID{}),
		trace.NewSpanContext(trace.SpanContextConfig{TraceFlags: trace.FlagsSampled}),
	} {
		if journeyOperation(r.WithContext(trace.ContextWithSpanContext(r.Context(), sc))) != "" {
			t.Fatal("inconsistent span context accepted")
		}
	}
}
