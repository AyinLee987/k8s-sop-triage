// Exercise the client-go JSONPath grammar and result cardinality in memory.
// All objects are synthetic. No resource discovery or API server is involved.
package kubequery

import (
	"encoding/json"
	"fmt"
	"reflect"
	"testing"

	"k8s.io/client-go/util/jsonpath"
)

func TestColumns(t *testing.T) {
	counts := make(map[string]int)
	parse := func(expr string) (*jsonpath.JSONPath, error) {
		j := jsonpath.New("column").AllowMissingKeys(true)
		return j, j.Parse("{" + expr + "}")
	}
	reject := func(expr, want string) {
		t.Helper()
		if _, err := parse(expr); err == nil || err.Error() != want {
			t.Fatalf("Parse(%q): got %v, want %q", expr, err, want)
		}
		counts["parse_errors"]++
	}
	check := func(key, expr string, object any, want ...any) {
		t.Helper()
		j, err := parse(expr)
		if err != nil {
			t.Fatalf("%s: parse: %v", key, err)
		}
		groups, err := j.FindResults(object)
		if err != nil || len(groups) != 1 {
			t.Fatalf("%s: got %d groups, error %v", key, len(groups), err)
		}
		var got []any
		for _, v := range groups[0] {
			got = append(got, v.Interface())
		}
		if !reflect.DeepEqual(got, want) {
			t.Fatalf("%s: got %v, want %v", key, got, want)
		}
		counts[key] = len(got)
	}

	type obj = map[string]any
	deployment := func(containers ...obj) obj {
		return obj{"spec": obj{"template": obj{"spec": obj{"containers": containers}}}}
	}
	const second = ".spec.template.spec.containers[1].image"
	const all = ".spec.template.spec.containers[*].image"
	app := obj{"name": "app", "image": "shop:v1"}
	proxy := obj{"name": "proxy", "image": "agent:v2"}
	one, two := deployment(app), deployment(app, proxy)
	j, err := parse(second)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := j.FindResults(one); err == nil || err.Error() != "array index out of bounds: index 1, length 1" {
		t.Fatalf("single container index 1: unexpected result: %v", err)
	}
	counts["index_errors"]++
	check("second_image", second, two, "agent:v2")
	check("single_all_images", all, one, "shop:v1")
	check("double_all_images", all, two, "shop:v1", "agent:v2")
	check("reversed_images", all, deployment(proxy, app), "agent:v2", "shop:v1")
	// A sparse response can produce the same two values even when the
	// second container has no visible image and the third supplies it.
	sparse := deployment(app, obj{"name": "other"}, proxy)
	check("sparse_all_images", all, sparse, "shop:v1", "agent:v2")
	check("sparse_second_image", second, sparse)

	reject("[.spec.ports[].port]", "invalid array index .spec.ports[")
	reject("[.spec.selector.app]", "invalid array index .spec.selector.app")
	service := obj{"spec": obj{
		"ports":    []obj{{"port": int64(443)}, {"port": int64(80)}},
		"selector": obj{"app": "web"},
	}}
	const ports = ".spec.ports[*].port"
	const selector = ".spec.selector.app"
	check("service_ports", ports, service, int64(443), int64(80))
	check("service_selector", selector, service, "web")
	check("missing_ports", ports, obj{"spec": obj{}})
	check("missing_app", selector, obj{"spec": obj{"selector": obj{"tier": "edge"}}})

	reject(`.metadata.labels["kubernetes.io/service-name"]`, `invalid array index "kubernetes.io/service-name"`)
	const escaped = `.metadata.labels.kubernetes\.io/service-name`
	const unescaped = ".metadata.labels.kubernetes.io/service-name"
	slice := func(labels obj) obj { return obj{"metadata": obj{"labels": labels}} }
	normal := slice(obj{"kubernetes.io/service-name": "shop"})
	check("dotted_label", escaped, normal, "shop")
	check("unescaped_label", unescaped, normal)
	check("missing_label", escaped, slice(obj{}))
	// A deliberately malformed nested map is a parser control only.
	nested := obj{"io/service-name": "decoy"}
	mixed := slice(obj{"kubernetes.io/service-name": "shop", "kubernetes": nested})
	check("dotted_with_decoy", escaped, mixed, "shop")
	check("nested_decoy", unescaped, mixed, "decoy")
	check("only_decoy", escaped, slice(obj{"kubernetes": nested}))

	data, err := json.Marshal(counts)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Println("COLUMNS", string(data))
}
