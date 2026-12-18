package kubequery

import (
	"encoding/json"
	"os"
	"strings"
	"testing"

	"k8s.io/client-go/util/jsonpath"
)

// Column syntax only. These are fixed, synthetic fields shared with the
// Python recognizer. kubectl's relaxed form supplies the outer braces and
// one leading dot before parsing. Never load a saved user's expression.
func TestDraftColumnForms(t *testing.T) {
	buf, err := os.ReadFile("column_forms.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases map[string][]string
	if err := json.Unmarshal(buf, &cases); err != nil {
		t.Fatal(err)
	}
	for _, kind := range []string{"normal", "wrapped_path", "quoted_key"} {
		if len(cases[kind]) == 0 {
			t.Fatal("missing cases", kind)
		}
		for _, expr := range cases[kind] {
			j := jsonpath.New("draft").AllowMissingKeys(true)
			err := j.Parse("{." + strings.TrimPrefix(expr, ".") + "}")
			if kind == "normal" {
				if err != nil {
					t.Errorf("%s: %v", expr, err)
				}
				continue
			}
			_, part, _ := strings.Cut(expr, "[")
			bad, _, _ := strings.Cut(part, "]")
			if err == nil || err.Error() != "invalid array index "+bad {
				t.Errorf("unexpected first index diagnostic for %s: %v", expr, err)
			}
		}
		t.Log(kind, len(cases[kind]))
	}
}
