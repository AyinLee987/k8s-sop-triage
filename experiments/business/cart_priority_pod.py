"""Render a disposable stock frontend with a loopback gRPC fixture."""

from pathlib import Path

import yaml

from experiments.business import recommendation_probe_pod as base

NAME = "cart-priority"
WORKER = Path(__file__).with_name("cart_priority_worker.py")
IMAGE = "us-central1-docker.pkg.dev/google-samples/microservices-demo/frontend:v0.10.3"
_ADDRESSES = (
    "PRODUCT_CATALOG_SERVICE_ADDR",
    "CURRENCY_SERVICE_ADDR",
    "CART_SERVICE_ADDR",
    "RECOMMENDATION_SERVICE_ADDR",
    "SHIPPING_SERVICE_ADDR",
    "CHECKOUT_SERVICE_ADDR",
    "AD_SERVICE_ADDR",
    "SHOPPING_ASSISTANT_SERVICE_ADDR",
)


def _frontend(security):
    deployments = [
        obj["spec"]["template"]["spec"]["containers"]
        for obj in yaml.safe_load_all(base.BASE.read_text(encoding="utf8"))
        if obj and obj["kind"] == "Deployment" and obj["metadata"]["name"] == "frontend"
    ]
    if len(deployments) != 1 or len(deployments[0]) != 1:
        raise ValueError("expected a single frontend server")
    source = deployments[0][0]
    if (
        source["name"] != "server"
        or source["image"] != IMAGE
        or source["securityContext"] != security
    ):
        raise ValueError("unexpected frontend image or security flags")
    addresses = [
        it["name"] for it in source["env"] if it["name"].endswith("_SERVICE_ADDR")
    ]
    if sorted(addresses) != sorted(_ADDRESSES):
        raise ValueError("unexpected frontend service addresses")

    env = {
        "LISTEN_ADDR": "127.0.0.1",
        "PORT": "8080",
        "ENV_PLATFORM": "local",
        "ENABLE_TRACING": "0",
        "ENABLE_PROFILER": "0",
        "GCE_METADATA_HOST": "127.0.0.1:14555",
        **dict.fromkeys(_ADDRESSES, "127.0.0.1:13550"),
    }
    return {
        "name": source["name"],
        "image": source["image"],
        "imagePullPolicy": "Never",
        "resources": source["resources"],
        "securityContext": source["securityContext"],
        "env": [{"name": key, "value": value} for key, value in env.items()],
    }


def render(namespace, order):
    if type(order) is not str or order not in ("forward", "reverse"):
        raise ValueError("unexpected order")
    ns, pod = base.render(namespace)
    for obj in (ns, pod):
        obj["metadata"]["labels"]["study"] = NAME
    pod["metadata"]["name"] = NAME
    spec = pod["spec"]
    spec["dnsPolicy"] = "None"
    spec["dnsConfig"] = {"nameservers": ["127.0.0.1"]}
    server, reader = spec["containers"]
    spec["containers"][0] = _frontend(server["securityContext"])
    reader["command"] = [
        "python",
        "-B",
        "-u",
        "-c",
        WORKER.read_text(encoding="utf8"),
        order,
    ]
    return ns, pod
