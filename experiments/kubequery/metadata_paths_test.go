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

// Compare the two ordinary table paths selected by all three authors on
// complete, absent and decoy rows. The last two rows are parser controls.
func TestOrdinaryAuthorColumns(t *testing.T) {
	for _, tc := range []struct{ parent, key, value string }{
		{"status", "phase", "Running"}, {"spec", "type", "ClusterIP"},
	} {
		type obj = map[string]any
		for _, row := range []struct {
			name   string
			data   obj
			expect string
		}{
			{"complete", obj{tc.key: tc.value}, tc.value},
			{"missing", obj{}, ""},
			{"decoy", obj{tc.key: tc.value, tc.key + "Other": "other"}, tc.value},
		} {
			object := obj{"metadata": obj{"name": row.name}, tc.parent: row.data}
			for path, want := range map[string]string{
				".metadata.name":               row.name,
				"." + tc.parent + "." + tc.key: row.expect,
			} {
				j := jsonpath.New("column").AllowMissingKeys(true)
				if err := j.Parse("{" + path + "}"); err != nil {
					t.Fatal(err)
				}
				got, err := j.FindResults(object)
				if err != nil || len(got) != 1 {
					t.Fatal(path, err)
				}
				if want == "" {
					if len(got[0]) != 0 {
						t.Fatal(path, "expected absent value")
					}
				} else if len(got[0]) != 1 || got[0][0].Interface() != want {
					t.Fatal(path, "unexpected projection")
				}
			}
		}
	}
}
