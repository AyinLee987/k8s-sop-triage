// Synthetic frontend entries for the offline, hash-pinned Holmes log tool.
package main

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/sirupsen/logrus"
)

type cartFilterCapture struct {
	t     *testing.T
	id    string
	lines []string
}

func (*cartFilterCapture) Levels() []logrus.Level { return logrus.AllLevels }
func (c *cartFilterCapture) Fire(e *logrus.Entry) error {
	// Copy the real fields, normalize only identifiers and timing. The real
	// handler response and the original log entry remain unchanged.
	row := e.Dup()
	row.Message, row.Level = e.Message, e.Level
	row.Data["http.req.id"] = c.id
	if row.Message == "request complete" {
		if _, ok := row.Data["http.resp.took_ms"].(int64); !ok {
			c.t.Fatal("missing duration")
		}
		row.Data["http.resp.took_ms"] = int64(4)
	}
	row.Time = time.Date(2025, 1, 1, 0, 0, 1, len(c.lines)*1000000, time.UTC)
	f := &logrus.JSONFormatter{
		FieldMap:        logrus.FieldMap{logrus.FieldKeyTime: "timestamp", logrus.FieldKeyLevel: "severity", logrus.FieldKeyMsg: "message"},
		TimestampFormat: time.RFC3339Nano,
	}
	wire, err := f.Format(row)
	if err != nil {
		c.t.Fatal("format synthetic log")
	}
	c.lines = append(c.lines, strings.TrimSuffix(string(wire), "\n"))
	return nil
}

func TestCartLogFilter(t *testing.T) {
	c := &cartFilterCapture{t: t}
	const failure = "rpc error: code = Unavailable desc = synthetic failure"
	const quote = "failed to get shipping quote: "
	for i, trial := range []struct{ name, failed, reason string }{
		{"cart_error", "GetCart", "could not retrieve cart: " + failure},
		{"convert_error", "Convert", quote + "failed to convert currency for shipping cost: " + failure},
		{"quote_error", "GetQuote", quote + failure},
		{"payment", "GetQuote", ""},
		{"ok", "", ""},
	} {
		c.id = fmt.Sprintf("example-%d", i+1)
		if trial.name == "payment" {
			quoteRouteTrial(t, trial.name, c)
			continue
		}
		var want []quoteRPC
		for _, method := range []string{"GetSupportedCurrencies", "GetCart", "ListRecommendations", "GetQuote", "Convert"} {
			if method == trial.failed {
				want = append(want, quoteRPC{method, "Unavailable"})
				break
			}
			want = append(want, quoteRPC{method, "OK"})
		}
		quoteTrial(t, trial.name, trial.reason, want, c)
	}
	if len(c.lines) != 19 {
		t.Fatal("unexpected log count")
	}
	data, err := json.Marshal(c.lines)
	if err != nil {
		t.Fatal("cannot encode synthetic logs")
	}
	fmt.Println("CART_FILTER", string(data))
}
