"""Render one disposable lab pod. No API requests, live data or payment credentials."""

import json
import random
from pathlib import Path

import yaml

from experiments.business import recommendation_probe_pod as base
from experiments.business.rejected_order_worker import DELAYS

NAME = "rejected-order"
WORKER = Path(__file__).with_name("rejected_order_worker.py")
IMAGE = base.IMAGE.replace("recommendationservice", "checkoutservice")
CHECKOUT_DIGEST = "6688da8718a92373cc149c8423936b342123060e86705804f9ffbc421bd2ae8f"
READER_DIGEST = "2f3eae327b743160033cec8662362e2190f9aa9a04a1ace1bd05f19106ed4bd3"


def plan(rep):
    if type(rep) is not int or rep not in (1, 2):
        raise ValueError("unexpected pod index")
    rng = random.Random(12900 + rep)
    return [case for _ in range(3) for case in rng.sample(sorted(DELAYS), 6)]


def render(namespace, rep):
    ns, pod = base.render(namespace)
    for doc in (ns, pod):
        doc["metadata"]["labels"]["study"] = NAME
    ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] = "restricted"
    pod["metadata"]["name"] = NAME
    spec = pod["spec"]
    spec.update(
        dnsPolicy="None",
        dnsConfig={"nameservers": ["127.0.0.1"]},
        activeDeadlineSeconds=95,
    )
    server, reader = spec["containers"]
    (source,) = [
        d["spec"]["template"]["spec"]["containers"]
        for d in yaml.safe_load_all(base.BASE.read_text(encoding="utf8"))
        if d
        and d["kind"] == "Deployment"
        and d["metadata"]["name"] == "checkoutservice"
    ]
    (entry,) = source
    if entry["image"] != IMAGE or entry["securityContext"] != server["securityContext"]:
        raise ValueError("unexpected checkout image or security settings")
    env = {
        service + "_SERVICE_ADDR": "127.0.0.1:13550"
        for service in (
            "CART",
            "PRODUCT_CATALOG",
            "PAYMENT",
            "SHIPPING",
            "CURRENCY",
            "EMAIL",
        )
    }
    if sorted(env) != sorted(
        x["name"] for x in entry["env"] if x["name"].endswith("_SERVICE_ADDR")
    ):
        raise ValueError("unexpected dependency")
    env.update(
        PORT="5050",
        ENABLE_TRACING="1",
        ENABLE_PROFILER="0",
        COLLECTOR_SERVICE_ADDR="127.0.0.1:14317",
        OTEL_SERVICE_NAME="checkoutservice",
        GCE_METADATA_HOST="127.0.0.1:14555",
    )
    server.update(
        image=IMAGE,
        resources=entry["resources"],
        ports=[{"containerPort": 5050}],
        env=[{"name": k, "value": v} for k, v in env.items()],
    )
    reader["command"] = [
        "python",
        "-B",
        "-u",
        "-c",
        WORKER.read_text(encoding="utf8"),
        json.dumps(plan(rep)),
    ]
    return ns, pod
