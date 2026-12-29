"""Build an isolated copy of the FL05 learning case. This module does not call Kubernetes."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = {
    "kubernetes-manifests-v0.10.3.yaml": "681b58e962f9fb1fa49854483f98ac52b01f53bae6fad7868dc758abcff86354",
    "ambient-v4.yaml": "e426bb6f48eb5d441766f2dc5ee54ecbcc50c9241ee7d1c7788ff52d538ad214",
}
INJECTION = "2e38be9d32aef036d4f5dc952dca3ff31591cf15f0f6517a9a661719398d57e5"
NAME = "sop-copy"
RELEASE = "2026.11.25-5"
TARGET = "emailservice:5000"
GOOD = "paymentservice:50051"
KEY = "PAYMENT_SERVICE_ADDR"


def require(ok):
    if not ok:
        raise ValueError("unverified lab resource")


def lesson():
    import yaml

    with (ROOT / "scenarios/boutique_v4.yaml").open(encoding="utf8") as f:
        for line in f:
            if line.startswith("- id: FL05\n"):
                break
        lines = [line]
        for line in f:
            if line.startswith("  confirm:"):
                break
            require(not line.startswith("- id:"))
            lines.append(line)
    data = "".join(lines)
    require(hashlib.sha256(data.encode()).hexdigest() == INJECTION)
    (spec,) = yaml.safe_load(data)
    require(
        spec["pool"] == "learn"
        and spec["settle_s"] == 120
        and spec["inject"][-1] == {"sleep": 25}
    )
    return spec["symptom"], spec["inject"]


def catalogue(ns):
    return f"productcatalogservice.{ns}.svc.cluster.local:3550"


def labels(ns):
    require(re.fullmatch("sop-copy-[a-f0-9]{12}", ns))
    return {"study": NAME, "instance": ns}


def render(ns):
    import yaml

    tags = labels(ns)
    namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": ns,
            "labels": {**tags, "pod-security.kubernetes.io/enforce": "restricted"},
        },
    }
    objects = []
    for file, checksum in BASE.items():
        body = (ROOT / "boutique" / file).read_text(encoding="utf8")
        require(hashlib.sha256(body.encode()).hexdigest() == checksum)
        for doc in yaml.safe_load_all(body):
            if not doc:
                continue
            kind = doc["kind"]
            meta = doc["metadata"]
            require(kind in {"Deployment", "Secret", "Service", "ServiceAccount"})
            if meta["name"] == "frontend-external":
                require(kind == "Service")
                continue
            meta["namespace"] = ns
            meta.setdefault("labels", {}).update(tags)
            if kind == "Service":
                require(doc["spec"].get("type", "ClusterIP") == "ClusterIP")
            if kind == "Deployment":
                t = doc["spec"]["template"]
                t["metadata"].setdefault("labels", {}).update(tags)
                pod = t["spec"]
                pod["automountServiceAccountToken"] = False
                ctx = pod.setdefault("securityContext", {})
                ctx["seccompProfile"] = {"type": "RuntimeDefault"}
                ctx.update(runAsNonRoot=True, runAsUser=1000, runAsGroup=1000)
                for c in pod.get("initContainers", []) + pod["containers"]:
                    c["imagePullPolicy"] = "Never"
                    c.setdefault("securityContext", {}).update(
                        allowPrivilegeEscalation=False, capabilities={"drop": ["ALL"]}
                    )
            objects.append(doc)

    require(sum(o["kind"] == "Deployment" for o in objects) == 15)
    objects.sort(
        key=lambda d: (
            d["kind"] == "Deployment",
            d["metadata"]["name"] == "loadgenerator",
        )
    )
    symptom, steps = lesson()
    changes = {}
    for name, i in (("checkoutservice", 0), ("currencyservice", 2)):
        args = steps[i]["kubectl"]
        require(
            args[:-1]
            == ["-n", "{ns}", "patch", "deployment", name, "--type=strategic", "-p"]
        )
        changes[name] = json.loads(args[-1])
    params = changes["checkoutservice"]["spec"]["template"]["spec"]["containers"][0][
        "env"
    ]
    require(
        {x["name"]: x["value"] for x in params}
        == {
            "RELEASE_TAG": RELEASE,
            KEY: TARGET,
            "PRODUCT_CATALOG_SERVICE_ADDR": catalogue("boutique"),
        }
    )
    next(x for x in params if x["name"] == "PRODUCT_CATALOG_SERVICE_ADDR")["value"] = (
        catalogue(ns)
    )
    side = changes["currencyservice"]["spec"]["template"]["spec"]["containers"][1]
    require(side["name"] == "log-shipper")
    side["imagePullPolicy"] = "Never"
    require(".boutique." not in json.dumps([changes, objects]))
    repair = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {"name": "server", "env": [{"name": KEY, "value": GOOD}]}
                    ]
                }
            }
        }
    }
    return namespace, objects, changes, repair, symptom
