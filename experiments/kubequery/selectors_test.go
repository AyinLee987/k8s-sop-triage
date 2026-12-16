// These checks exercise the pinned selector parsers on in-memory sets only.
// Resource-specific field validation and API server behavior are outside this test.
package kubequery

import (
	"encoding/json"
	"fmt"
	"slices"
	"testing"

	"k8s.io/apimachinery/pkg/fields"
	"k8s.io/apimachinery/pkg/labels"
)

type sample struct {
	fields fields.Set
	labels labels.Set
}

func TestSelectors(t *testing.T) {
	// A label with an empty value is present. The literal value "null"
	// on a different key does not imply the presence of a "null" key.
	objects := []sample{
		{fields.Set{"metadata.name": "null"}, labels.Set{"tier": "blue", "null": ""}},
		{fields.Set{"metadata.name": "east"}, labels.Set{"tier": "null", "null": "no"}},
		{fields.Set{"metadata.name": "west"}, labels.Set{"tier": "blue"}},
		{fields.Set{"metadata.name": "south"}, labels.Set{"tier": "null"}},
	}
	counts := make(map[string]int)

	// Parse errors and a valid query with zero matches are different outcomes.
	for _, expr := range []string{"null", "metadata.name"} {
		if _, err := fields.ParseSelector(expr); err == nil {
			t.Fatalf("field selector %q should be rejected", expr)
		}
		counts["field_parse_errors"]++
	}
	if _, err := labels.Parse("tier in ("); err == nil {
		t.Fatal("unclosed label value set should be rejected")
	}
	counts["label_parse_errors"]++

	check := func(key string, population []sample, fieldExpr, labelExpr string, want ...string) {
		t.Helper()
		fs, err := fields.ParseSelector(fieldExpr)
		if err != nil {
			t.Fatalf("%s: field selector rejected: %v", key, err)
		}
		ls, err := labels.Parse(labelExpr)
		if err != nil {
			t.Fatalf("%s: label selector rejected: %v", key, err)
		}
		if fs.Empty() != (fieldExpr == "") || ls.Empty() != (labelExpr == "") {
			t.Fatalf("%s: unexpected empty selector", key)
		}
		var got []string
		for _, obj := range population {
			if fs.Matches(obj.fields) && ls.Matches(obj.labels) {
				got = append(got, obj.fields["metadata.name"])
			}
		}
		if !slices.Equal(got, want) {
			t.Fatalf("%s: matched %v, expected %v", key, got, want)
		}
		counts[key] = len(got)
	}

	// With both inputs spelled "null", clearing only the invalid field
	// retains a real label constraint. Clearing both expands the result.
	check("clear_field_only", objects, "", "null", "null", "east")
	check("clear_both", objects, "", "", "null", "east", "west", "south")
	withoutKey := objects[2:]
	check("absent_clear_field_only", withoutKey, "", "null")
	check("absent_clear_both", withoutKey, "", "", "west", "south")

	check("field_value_null", objects, "metadata.name=null", "", "null")
	check("label_value_null", objects, "", "tier=null", "east", "south")
	check("label_empty_value", objects, "", "null=", "null")
	check("both_match", objects, "metadata.name=east", "tier=null", "east")
	check("disjoint", objects, "metadata.name=null", "tier=null")
	check("ordinary_label", objects, "", "tier=blue", "null", "west")

	data, err := json.Marshal(counts)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Println("SELECTORS", string(data))
}
