// Run fixed synthetic lists through kubectl's custom column printer in memory.
// There is no command execution, API client, configuration or external input.
package main

import (
	"encoding/json"
	"os"
	"strings"

	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/kubectl/pkg/cmd/get"
)

type observation struct {
	Case    string `json:"case"`
	Kind    string `json:"kind"`
	Variant string `json:"variant"`
	Columns string `json:"columns"`
	Stdout  string `json:"stdout"`
	Stderr  string `json:"stderr"`
}

type object = map[string]any

func services(missing bool) *unstructured.UnstructuredList {
	service := func(name, app string, numbers ...int64) unstructured.Unstructured {
		var ports []any
		for _, number := range numbers {
			ports = append(ports, object{"port": number})
		}
		return unstructured.Unstructured{Object: object{
			"apiVersion": "v1", "kind": "Service",
			"metadata": object{"name": name},
			"spec":     object{"ports": ports, "selector": object{"app": app}},
		}}
	}
	list := &unstructured.UnstructuredList{
		Object: object{"apiVersion": "v1", "kind": "ServiceList"},
		Items: []unstructured.Unstructured{
			service("frontend", "store", 80, 443),
			service("internal", "backend", 9000),
		},
	}
	if missing {
		unstructured.RemoveNestedField(list.Items[0].Object, "spec", "selector", "app")
	}
	return list
}

func slices(missing bool) *unstructured.UnstructuredList {
	const version = "discovery.k8s.io/v1"
	const key = "kubernetes.io/service-name"
	slice := func(name, service string) unstructured.Unstructured {
		return unstructured.Unstructured{Object: object{
			"apiVersion": version, "kind": "EndpointSlice",
			"metadata": object{"name": name, "labels": object{key: service}},
		}}
	}
	list := &unstructured.UnstructuredList{
		Object: object{"apiVersion": version, "kind": "EndpointSliceList"},
		Items: []unstructured.Unstructured{
			slice("edge-a", "frontend"),
			slice("edge-b", "internal"),
		},
	}
	if missing {
		unstructured.RemoveNestedField(list.Items[0].Object, "metadata", "labels", key)
	}
	return list
}

func capture(name, kind, variant, columns string, list *unstructured.UnstructuredList) observation {
	var out strings.Builder
	printer, err := get.NewCustomColumnsPrinterFromSpec(columns, nil, false)
	if err == nil {
		err = printer.PrintObj(list, &out)
	}
	row := observation{Case: name, Kind: kind, Variant: variant, Columns: columns, Stdout: out.String()}
	if err != nil {
		row.Stderr = "error: " + err.Error() + "\n"
	}
	return row
}

func main() {
	if len(os.Args) != 1 {
		os.Exit(2)
	}
	const name = "NAME:.metadata.name"
	rows := make([]observation, 0, 12)
	for _, resource := range []struct {
		prefix, kind, original, repaired string
		build                            func(bool) *unstructured.UnstructuredList
	}{
		{"service", "services",
			name + ",PORTS:[.spec.ports[].port],APP:[.spec.selector.app]",
			name + ",PORTS:.spec.ports[*].port,APP:.spec.selector.app", services},
		{"slice", "endpointslices",
			name + `,SERVICE:.metadata.labels["kubernetes.io/service-name"]`,
			name + `,SERVICE:.metadata.labels.kubernetes\.io/service-name`, slices},
	} {
		for _, suffix := range []string{"complete", "missing"} {
			for _, variant := range []struct{ mode, columns string }{
				{"original", resource.original}, {"dropped", name}, {"repaired", resource.repaired},
			} {
				list := resource.build(suffix == "missing")
				rows = append(rows, capture(resource.prefix+"_"+suffix, resource.kind, variant.mode, variant.columns, list))
			}
		}
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", "  ")
	if err := enc.Encode(rows); err != nil {
		os.Exit(1)
	}
}
