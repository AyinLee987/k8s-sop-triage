// Keep every synthetic frontend page and its GetQuote receivers in one process.
// An example-N alias denotes a position within this page only.
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"slices"
	"testing"

	"github.com/sirupsen/logrus"
)

type quoteBatchCapture struct {
	*cartFilterCapture
	seen     map[string]bool
	original string
	bound    int
}

func (c *quoteBatchCapture) Fire(e *logrus.Entry) error {
	events := [...]string{"request started", "view user cart", "request error", "request complete"}
	index := len(c.lines) - len(events)*c.bound
	id, ok := e.Data["http.req.id"].(string)
	if !ok || id == "" || index < 0 || index >= len(events) || e.Message != events[index] {
		c.t.Fatal("unexpected frontend event in quote batch")
	}
	if index == 0 {
		if c.original != "" || c.seen[id] {
			c.t.Fatal("overlapping or repeated cart in quote batch")
		}
		c.original = id
		c.seen[id] = true
		c.id = fmt.Sprintf("example-%d", c.bound+1)
	}
	if id != c.original {
		c.t.Fatal("different cart identities in one event sequence")
	}
	// Use the page's cumulative line count for the formatter clock.
	return c.cartFilterCapture.Fire(e)
}

// quoteReturnWithHook has checked the tap against the client and the single
// transport attempt. Finish this binding before allowing another request.
func (c *quoteBatchCapture) checkArrival(id string) {
	if id == "" || id != c.original || len(c.lines) != 4*(c.bound+1) {
		c.t.Fatal("unpaired quote batch receiver")
	}
	c.bound++
	c.original = ""
}

type quoteBatch struct {
	Lines        []string            `json:"lines"`
	Observations []returnObservation `json:"observations"`
}

func TestQuoteBatch(t *testing.T) {
	cycle := [...]string{"handler", "payment", "interceptor", "after", "client", "recommendation", "recover_both"}
	want := []quoteRPC{
		{"GetSupportedCurrencies", "OK"}, {"GetCart", "OK"},
		{"ListRecommendations", "OK"}, {"GetQuote", "Unimplemented"},
	}
	seen := make(map[string]bool)
	first := make(map[int][]string)
	var groups []quoteBatch
	// Both eight-request runs get fresh peers and identities. Use the same
	// call site throughout, retaining the actual HTTP response byte counts.
	for _, size := range []int{8, 8, 38} {
		for _, mode := range []string{"homogeneous", "one", "mixed"} {
			c := &quoteBatchCapture{cartFilterCapture: &cartFilterCapture{t: t}, seen: seen}
			var rows []returnObservation
			for i := 0; i < size; i++ {
				name := "handler"
				if mode == "one" && i == size-1 {
					name = "recover_both"
				} else if mode == "mixed" {
					name = cycle[i%len(cycle)]
				}
				r := quoteReturnWithHook(t, name, c)
				if c.bound != i+1 || c.original != "" || r.Case != name || r.Tap != 1 ||
					r.HTTP != 500 || r.Warning || !slices.Equal(r.RPCs, want) {
					t.Fatal("unexpected cart outcome or binding in quote batch")
				}
				rows = append(rows, r)
			}
			if len(c.lines) != 4*size || len(rows) != size {
				t.Fatal("incomplete quote batch")
			}
			if prior, ok := first[size]; ok {
				if !slices.Equal(c.lines, prior) {
					t.Fatal("frontend page differs between equal-size quote batches")
				}
			} else {
				first[size] = c.lines
			}
			groups = append(groups, quoteBatch{Lines: c.lines, Observations: rows})
		}
	}
	if len(groups) != 9 || len(seen) != 162 {
		t.Fatal("unexpected quote batch or identity count")
	}
	data, err := json.Marshal(groups)
	if err != nil {
		t.Fatal("cannot encode quote batches")
	}
	for id := range seen {
		if bytes.Contains(data, []byte(id)) {
			t.Fatal("original cart identity in batch output")
		}
	}
	fmt.Println("QUOTE_BATCH", string(data))
}
