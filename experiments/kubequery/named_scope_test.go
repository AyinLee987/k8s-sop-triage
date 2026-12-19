package kubequery

import (
	"testing"

	"k8s.io/apimachinery/pkg/fields"
)

// Independent of the Python comparison: only the versioned field-selector library
// decides which of these in-memory objects a given expression can admit.
func TestLiteralObjectNames(t *testing.T) {
	names := []string{"frontend", "cart-a", "cart-b", "null", "cart.a"}
	singletons := make(map[string]fields.Selector)
	for _, name := range names {
		for _, op := range []string{"=", "=="} {
			expr := "metadata.name" + op + name
			selector, err := fields.ParseSelector(expr)
			if err != nil {
				t.Fatal(err)
			}
			for _, object := range names {
				if selector.Matches(fields.Set{"metadata.name": object}) != (name == object) {
					t.Fatalf("unexpected object for %s", expr)
				}
			}
			singletons[expr] = selector
		}
	}
	matching, disjoint := 0, 0
	for _, first := range singletons {
		for _, second := range singletons {
			shared := false
			for _, object := range names {
				row := fields.Set{"metadata.name": object}
				shared = shared || (first.Matches(row) && second.Matches(row))
			}
			if shared {
				matching++
			} else {
				disjoint++
			}
		}
	}
	if matching != 20 || disjoint != 80 {
		t.Fatalf("unexpected overlap %d and disjoint %d", matching, disjoint)
	}
	t.Logf("same name: %d, disjoint: %d", matching, disjoint)
}
