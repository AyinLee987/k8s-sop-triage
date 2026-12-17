// Capture the frontend lines and the receiver of the fourth cart request
// together. The synthetic example IDs are local to a tape, never join keys.
package main

import (
	"encoding/json"
	"fmt"
	"slices"
	"testing"

	"github.com/sirupsen/logrus"
)

type linkedFrontend struct {
	*cartFilterCapture
	seen     map[string]bool
	original string
	count    int
	open     bool
	bound    bool
}

func (c *linkedFrontend) Fire(e *logrus.Entry) error {
	id, ok := e.Data["http.req.id"].(string)
	if !ok || id == "" {
		c.t.Fatal("missing frontend identity")
	}
	if e.Message == "request started" {
		if c.open || c.seen[id] {
			c.t.Fatal("overlapping or repeated cart request")
		}
		c.open = true
		c.seen[id] = true
		c.original = id
		c.count++
		c.id = fmt.Sprintf("example-%d", c.count)
	}
	if !c.open || id != c.original {
		c.t.Fatal("unbound frontend event")
	}
	if e.Message == "request complete" {
		c.open = false
	}
	// The existing formatter copies the entry and normalizes only the
	// synthetic request ID, timestamp and elapsed time on that copy.
	return c.cartFilterCapture.Fire(e)
}

func (c *linkedFrontend) checkArrival(id string) {
	if c.bound || c.open || c.count != 4 || id == "" || id != c.original {
		c.t.Fatal("receiver does not match the fourth cart request")
	}
	c.bound = true
}

type linkedObservation struct {
	Lines       []string          `json:"lines"`
	Observation returnObservation `json:"observation"`
}

func linkedQuoteTrial(t *testing.T, name string, seen map[string]bool) linkedObservation {
	t.Helper()
	c := &linkedFrontend{cartFilterCapture: &cartFilterCapture{t: t}, seen: seen}
	// Re-run the four background requests from TestCartLogFilter. Do not
	// splice a separately recorded frontend page onto the receiver probe.
	background := func(trial, failed, reason string) {
		t.Helper()
		var want []quoteRPC
		for _, m := range []string{"GetSupportedCurrencies", "GetCart", "ListRecommendations", "GetQuote", "Convert"} {
			if m == failed {
				want = append(want, quoteRPC{m, "Unavailable"})
				break
			}
			want = append(want, quoteRPC{m, "OK"})
		}
		quoteTrial(t, trial, reason, want, c)
	}
	const failure = "rpc error: code = Unavailable desc = synthetic failure"
	const quote = "failed to get shipping quote: "
	background("cart_error", "GetCart", "could not retrieve cart: "+failure)
	background("convert_error", "Convert", quote+"failed to convert currency for shipping cost: "+failure)
	background("quote_error", "GetQuote", quote+failure)
	if c.count != 3 || len(c.lines) != 12 {
		t.Fatal("unexpected cart prefix")
	}
	observed := quoteReturnWithHook(t, name, c)
	background("ok", "", "")
	size := 19
	if observed.HTTP == 200 {
		size-- // The fourth request has no error line.
	}
	if !c.bound || c.open || c.count != 5 || len(c.lines) != size {
		t.Fatal("incomplete linked quote trial")
	}
	return linkedObservation{Lines: c.lines, Observation: observed}
}

func TestQuoteLinked(t *testing.T) {
	seen := make(map[string]bool)
	var rows []linkedObservation
	for _, name := range []string{"payment", "recommendation", "interceptor", "handler", "after", "client", "ok"} {
		row := linkedQuoteTrial(t, name, seen)
		if row.Observation.HTTP == 500 && len(rows) > 0 && !slices.Equal(rows[0].Lines, row.Lines) {
			t.Fatal("different frontend observations for failed quote controls")
		}
		rows = append(rows, row)
	}
	if len(seen) != 5*len(rows) {
		t.Fatal("incomplete cart identity set")
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode linked observations")
	}
	fmt.Println("QUOTE_LINKED", string(data))
}

func TestQuoteRecovery(t *testing.T) {
	const un = "Unimplemented"
	seen := make(map[string]bool)
	count := make(map[int]int)
	first := make(map[int]linkedObservation)
	var rows []linkedObservation
	for _, trial := range []struct {
		name string
		want [4]string // method, server interceptor, inner client, caller
	}{
		{"payment", [4]string{"", "", un, un}},
		{"recommendation", [4]string{"", "", un, un}},
		{"interceptor", [4]string{"", un, un, un}},
		{"handler", [4]string{un, un, un, un}},
		{"after", [4]string{"OK", un, un, un}},
		{"client", [4]string{"OK", "OK", "OK", un}},
		{"ok", [4]string{"OK", "OK", "OK", "OK"}},
		{"recover_both", [4]string{un, "OK", "OK", un}},
		{"recover_server", [4]string{un, "OK", "OK", "OK"}},
		{"recover_client", [4]string{un, un, un, "OK"}},
		{"recover_after", [4]string{"OK", un, un, "OK"}},
	} {
		row := linkedQuoteTrial(t, trial.name, seen)
		r := row.Observation
		if len(r.RPCs) < 4 || r.RPCs[3].Method != "GetQuote" || r.Tap != 1 {
			t.Fatal("missing target quote observation")
		}
		got := [4]string{r.Method, r.Dispatch, r.InnerClient, r.RPCs[3].Status}
		if got != trial.want {
			t.Fatal("unexpected sequence at quote return boundaries")
		}
		// A hidden change must not be detectable from either frontend
		// page or the outer caller's RPC and error records.
		if prior, ok := first[r.HTTP]; ok {
			if !slices.Equal(row.Lines, prior.Lines) || !slices.Equal(r.RPCs, prior.Observation.RPCs) ||
				r.Error != prior.Observation.Error || r.Warning != prior.Observation.Warning {
				t.Fatal("different frontend observations within an HTTP outcome")
			}
		} else {
			first[r.HTTP] = row
		}
		count[r.HTTP]++
		rows = append(rows, row)
	}
	if len(rows) != 11 || len(seen) != 55 || count[500] != 7 || count[200] != 4 {
		t.Fatal("incomplete recovery controls or cart identities")
	}
	data, err := json.Marshal(rows)
	if err != nil {
		t.Fatal("cannot encode quote recovery observations")
	}
	fmt.Println("QUOTE_RECOVERY", string(data))
}
