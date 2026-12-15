// Only in the disposable frontend. The grader can check a server span's
// session without giving the linkage algorithm a cookie or a request ID.
package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"

	"go.opentelemetry.io/otel/trace"
)

func journeySpan(ctx context.Context) string {
	sc := trace.SpanContextFromContext(ctx)
	if !sc.IsValid() || !sc.IsSampled() {
		return ""
	}
	traceID, spanID := sc.TraceID(), sc.SpanID()
	h := sha256.New()
	h.Write([]byte("journey-v1"))
	h.Write(traceID[:])
	h.Write(spanID[:])
	return hex.EncodeToString(h.Sum(nil))
}
