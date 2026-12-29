"""Offline release and in-place CPU changes for an isolated FL04 learning copy."""

from __future__ import annotations

import hashlib
import json
import re

import yaml

from experiments.business import incident_copy
from experiments.business.incident_copy import ROOT, require

SCENARIO = "6fc4edafd9eeb9be8595b605a79e19b7df28a94489d2146b66a9f32a08e42777"
RELEASE = "2026.11.25-4"
ORDER = ("frontend", "recommendationservice", "checkoutservice", "cartservice")
LIMITS = ("25m", "200m")


def render(ns):
    """Return the restricted base, four ordered strategic patches and public symptom."""
    namespace, items, _, _, _ = incident_copy.render(ns)
    bank = (ROOT / "scenarios/boutique_v4.yaml").read_text(encoding="utf8")
    (case,) = re.findall(r"(?ms)^- id: FL04\n.*?(?=^- id: |\Z)", bank)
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
    netem = ROOT / "scenarios/netem/injector-boutique-v4-FL04.yaml"
    params = re.findall(
        r"^ +for spec in (.+); do$", netem.read_text(encoding="utf8"), re.MULTILINE
    )
    require(params == ['"productcatalogservice|delay 205ms 62ms"'] * 2)

    changes = {}
    for name, step in zip(ORDER, lesson["inject"][::2], strict=True):
        args = step["kubectl"]
        require(
            args[:-1]
            == ["-n", "{ns}", "patch", "deployment", name, "--type=strategic", "-p"]
        )
        changes[name] = json.loads(args[-1])
    _, side = changes["cartservice"]["spec"]["template"]["spec"]["containers"]
    require(side["name"] == "log-shipper")
    side["imagePullPolicy"] = "Never"
    return namespace, items, changes, lesson["symptom"]


def state(pod: dict, target: str) -> bool:
    """Match the frontend Pod spec to reported resources, without inferring cpu.max."""
    try:
        meta, status = pod["metadata"], pod["status"]
        tags = incident_copy.labels(meta["namespace"])
        (server,) = pod["spec"]["containers"]
        (current,) = status["containerStatuses"]
        return (
            target in LIMITS
            and pod["apiVersion"] == "v1"
            and pod["kind"] == "Pod"
            and meta["name"].startswith("frontend-")
            and isinstance(meta["uid"], str)
            and bool(meta["uid"])
            and not meta.get("deletionTimestamp")
            and {**tags, "app": "frontend"}.items() <= meta["labels"].items()
            and server["name"] == current["name"] == "server"
            and [v["value"] for v in server["env"] if v["name"] == "RELEASE_TAG"]
            == [RELEASE]
            and status["phase"] == "Running"
            and current["ready"] is True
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
            == "25m"
            and server["resources"]["limits"]["cpu"]
            == current["resources"]["limits"]["cpu"]
            == target
            and (
                "allocatedResources" not in current
                or current["allocatedResources"]["cpu"] == "25m"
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
    require(isinstance(meta.get("resourceVersion"), str) and meta["resourceVersion"])
    cpu = "/spec/containers/0/resources/limits/cpu"
    checks = {
        "/metadata/uid": meta["uid"],
        "/metadata/resourceVersion": meta["resourceVersion"],
        "/spec/containers/0/name": "server",
        "/spec/containers/0/resources/requests/cpu": "25m",
        cpu: old,
    }
    patch = [{"op": "test", "path": k, "value": v} for k, v in checks.items()]
    return [*patch, {"op": "replace", "path": cpu, "value": target}]
