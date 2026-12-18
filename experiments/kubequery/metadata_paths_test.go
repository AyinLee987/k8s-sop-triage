// The printer accepts all these paths. Compare the cells, not just the exit status.
package kubequery

import (
	"testing"

	"k8s.io/client-go/util/jsonpath"
)

func TestMetadataPaths(t *testing.T) {
	type obj = map[string]any
	for _, tc := range []struct {
		field, key, prefix, escaped, value string
	}{
		{"annotations", "deployment.kubernetes.io/revision", "deployment", `deployment\.kubernetes\.io/revision`, "17"},
		{"labels", "kubernetes.io/service-name", "kubernetes", `kubernetes\.io/service-name`, "web"},
	} {
		t.Run(tc.field, func(t *testing.T) {
			check := func(fields obj, path string, want ...string) {
				t.Helper()
				expr := "{.metadata." + tc.field + "." + path + "}"
				j := jsonpath.New("column").AllowMissingKeys(true)
				if err := j.Parse(expr); err != nil {
					t.Fatal(err)
				}
				groups, err := j.FindResults(obj{"metadata": obj{tc.field: fields}})
				if err != nil || len(groups) != 1 || len(groups[0]) != len(want) {
					t.Fatalf("%s: wrong cell count: %v %v", expr, groups, err)
				}
				for i, v := range groups[0] {
					if v.Interface() != want[i] {
						t.Fatalf("%s: unexpected value", expr)
					}
				}
			}
			for _, prefix := range []bool{false, true} {
				for _, present := range []bool{false, true} {
					fields := obj{"team": "demo"}
					if prefix {
						fields[tc.prefix] = "other"
					}
					if present {
						fields[tc.key] = tc.value
					}
					// A first component, even if present, is a scalar.
					check(fields, tc.key)
					check(fields, "team", "demo")
					if present {
						check(fields, tc.escaped, tc.value)
					} else {
						check(fields, tc.escaped)
					}
				}
			}
		})
	}
}
