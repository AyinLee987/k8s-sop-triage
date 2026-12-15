// For the disposable loopback frontend only.
package main

import (
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"regexp"
	"strings"

	"go.opentelemetry.io/otel/trace"
)

var (
	journeySessionPattern = regexp.MustCompile(`^b05e0001-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
	journeyParentPattern  = regexp.MustCompile(`^00-[0-9a-f]{32}-[0-9a-f]{16}-01$`)
)

// The inbound parent identifies one client operation across redirect hops.
// Each local server span can have a different ID, or tracing can be disabled.
func journeyOperation(r *http.Request) string {
	if r == nil {
		return ""
	}
	session, _ := r.Context().Value(ctxKeySessionID{}).(string)
	if !journeySessionPattern.MatchString(session) {
		return ""
	}
	var header string
	for key, values := range r.Header {
		if strings.EqualFold(key, "traceparent") {
			if header != "" || len(values) != 1 || !journeyParentPattern.MatchString(values[0]) {
				return ""
			}
			header = values[0]
		}
	}
	if header == "" {
		return ""
	}
	// Decode the header directly. A failed extraction must never fall back
	// to a valid span already present in the request context.
	traceID, err := trace.TraceIDFromHex(header[3:35])
	if err != nil {
		return ""
	}
	parentID, err := trace.SpanIDFromHex(header[36:52])
	if err != nil {
		return ""
	}
	current := trace.SpanContextFromContext(r.Context())
	if !current.Equal(trace.SpanContext{}) && (!current.IsValid() || current.TraceID() != traceID) {
		return ""
	}
	h := sha256.New()
	h.Write([]byte("journey-v1"))
	h.Write(traceID[:])
	h.Write(parentID[:])
	return hex.EncodeToString(h.Sum(nil))
}
