"""Offline release and in-place CPU changes for an isolated FL08 learning copy."""

from __future__ import annotations

import hashlib
import json
import re

from experiments.business import incident_copy
from experiments.business.incident_copy import ROOT, require

SCENARIO = "8c89ca3dba0d372b2e4a5a839e00e16a79bf185c24a4c4e46c742980cb474183"
RELEASE = "2026.11.25-8"
ORDER = ("cartservice", "shippingservice", "frontend")
LIMITS = ("30m", "300m")


def render(ns):
    """Return the restricted base, three ordered strategic patches and public symptom."""
    import yaml

    namespace, items, _, _, _ = incident_copy.render(ns)
    bank = (ROOT / "scenarios/boutique_v4.yaml").read_text(encoding="utf8")
    (case,) = re.findall(r"(?ms)^- id: FL08\n.*?(?=^- id: |\Z)", bank)
    require(hashlib.sha256(case.encode()).hexdigest() == SCENARIO)
    # Stop before the injector operations. Nothing from the injector is rendered.
    release, pause, _ = case.partition("  - sleep: 25\n")
    require(pause)
    (lesson,) = yaml.safe_load(release)
    require(
        lesson["pool"] == "learn"
        and lesson["settle_s"] == 120
        and lesson["release"]["tag"] == RELEASE
        and len(lesson["inject"]) == 2 * len(ORDER)
    )
    netem = ROOT / "scenarios/netem/injector-boutique-v4-FL08.yaml"
    params = re.findall(
        r"^ +for spec in (.+); do$", netem.read_text(encoding="utf8"), re.MULTILINE
    )
    require(params == ['"recommendationservice|delay 285ms 86ms"'] * 2)

    changes = {}
    for name, step in zip(ORDER, lesson["inject"][::2], strict=True):
        args = step["kubectl"]
        require(
            args[:-1]
            == ["-n", "{ns}", "patch", "deployment", name, "--type=strategic", "-p"]
        )
        changes[name] = json.loads(args[-1])
    _, side = changes["shippingservice"]["spec"]["template"]["spec"]["containers"]
    require(side["name"] == "log-shipper")
    side["imagePullPolicy"] = "Never"
    (frontend,) = changes["frontend"]["spec"]["template"]["spec"]["containers"]
    (address,) = [
        e for e in frontend["env"] if e["name"] == "RECOMMENDATION_SERVICE_ADDR"
    ]
    require(address["value"] == "recommendationservice.boutique.svc.cluster.local:8080")
    address["value"] = f"recommendationservice.{ns}.svc.cluster.local:8080"
    require(".boutique." not in json.dumps([changes, items]))
    return namespace, items, changes, lesson["symptom"]


def state(pod: dict, target: str) -> bool:
    """Match the cartservice Pod spec to reported resources, without inferring cpu.max."""
    try:
        meta, status = pod["metadata"], pod["status"]
        tags = incident_copy.labels(meta["namespace"])
        (server,) = pod["spec"]["containers"]
        (current,) = status["containerStatuses"]
        return (
            target in LIMITS
            and pod["apiVersion"] == "v1"
            and pod["kind"] == "Pod"
            and meta["name"].startswith("cartservice-")
            and isinstance(meta["uid"], str)
            and bool(meta["uid"].strip())
            and pod["spec"].get("hostNetwork", False) is False
            and not meta.get("deletionTimestamp")
            and {**tags, "app": "cartservice"}.items() <= meta["labels"].items()
            and server["name"] == current["name"] == "server"
            and [v["value"] for v in server["env"] if v["name"] == "RELEASE_TAG"]
            == [RELEASE]
            and status["phase"] == "Running"
            and current["ready"] is True
            and type(current["restartCount"]) is int
            and current["restartCount"] == 0
            and isinstance(current["state"]["running"], dict)
            and not status.get("resize")
            and not any(
                c["type"] in ("PodResizePending", "PodResizeInProgress")
                and c["status"] != "False"
                for c in status.get("conditions", [])
            )
            and server["resources"]["requests"]["cpu"]
            == current["resources"]["requests"]["cpu"]
            == "30m"
            and server["resources"]["limits"]["cpu"]
            == current["resources"]["limits"]["cpu"]
            == target
            and (
                "allocatedResources" not in current
                or current["allocatedResources"]["cpu"] == "30m"
            )
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def resize(pod: dict, target: str) -> list[dict]:
    """Build a guarded JSON Patch for the verified Pod's resize subresource."""
    require(target in LIMITS)
    old = next((limit for limit in LIMITS if state(pod, limit)), None)
    require(old is not None)
    meta = pod["metadata"]
    require(
        isinstance(meta.get("resourceVersion"), str) and meta["resourceVersion"].strip()
    )
    cpu = "/spec/containers/0/resources/limits/cpu"
    checks = {
        "/metadata/uid": meta["uid"],
        "/metadata/resourceVersion": meta["resourceVersion"],
        "/spec/containers/0/name": "server",
        "/spec/containers/0/resources/requests/cpu": "30m",
        cpu: old,
    }
    patch = [{"op": "test", "path": k, "value": v} for k, v in checks.items()]
    return [*patch, {"op": "replace", "path": cpu, "value": target}]
