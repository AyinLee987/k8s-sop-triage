"""Render two isolated catalog probe targets without contacting Kubernetes."""

from copy import deepcopy

from experiments.business import incident_copy


def render(ns: str) -> tuple[dict, list[dict]]:
    """Return the restricted namespace and the stock and delayed Pods, in order."""
    namespace, objects, *_ = incident_copy.render(ns)
    (template,) = (
        obj["spec"]["template"]
        for obj in objects
        if obj["kind"] == "Deployment"
        and obj["metadata"]["name"] == "productcatalogservice"
    )
    stock = {"apiVersion": "v1", "kind": "Pod", **deepcopy(template)}
    stock["metadata"].update(name="catalog-a", namespace=ns)
    spec = stock["spec"]
    del spec["serviceAccountName"]
    spec["restartPolicy"] = "Never"
    incident_copy.require(spec["automountServiceAccountToken"] is False)

    delayed = deepcopy(stock)
    delayed["metadata"]["name"] = "catalog-b"
    (server,) = delayed["spec"]["containers"]
    incident_copy.require(all(v["name"] != "EXTRA_LATENCY" for v in server["env"]))
    server["env"].append({"name": "EXTRA_LATENCY", "value": "205ms"})
    return namespace, [stock, delayed]
