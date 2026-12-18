"""Image attribution under a stale template, a failing sidecar and partial information."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_branch_replica_replay import APPS, make

from triage.agents import RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools

REASONS = ("ErrImageNeverPull", "ImagePullBackOff", "ErrImagePull", "InvalidImageName")
MODES = ("single", "old", "proxy", "proxy_first")
GAPS = (
    "no_image",
    "wrong_owner",
    "deleting",
    "duplicate_spec",
    "duplicate_status",
    "two_waiting",
    "foreign_status",
    "wrong_template",
    "missing_template",
    "other_namespace",
    "no_template_image",
    "no_named_container",
    "hidden",
)
MARKER = "fake-private-image-marker"


def setup(app, mode, reason="ErrImageNeverPull"):
    c, name = make(app, "image", mixed=False)
    pod = c.pods[name]
    meta = pod["metadata"]
    specs = pod["spec"]["containers"]
    states = pod["status"]["containerStatuses"]
    template = c.deploys[app]["spec"]["template"]["spec"]["containers"]
    states[0]["state"]["waiting"]["reason"] = reason
    if mode == "old":
        specs[0]["image"] = "old-release:v8"
    if mode in ("proxy", "proxy_first", "two_waiting"):
        proxy = {"name": "proxy", "image": "mesh-proxy:v2"}
        specs.append(proxy)
        template.append(deepcopy(proxy))
        states.append({**deepcopy(states[0]), "name": "proxy"})
        if mode != "two_waiting":
            states[0].update(ready=True, state={"running": {"startedAt": meta["creationTimestamp"]}})
        if mode == "proxy_first":
            states.reverse()
            specs.reverse()
    if mode == "wrong_owner":
        meta["ownerReferences"][0]["controller"] = False
    if mode == "deleting":
        meta["deletionTimestamp"] = "2026-11-20T10:04:00Z"
    if mode == "no_image":
        del specs[0]["image"]
    if mode == "duplicate_spec":
        specs.append(deepcopy(specs[0]))
    if mode == "duplicate_status":
        states.append(deepcopy(states[0]))
    if mode == "foreign_status":
        states[0]["image"] = "other:v2"
    if mode == "no_template_image":
        del template[0]["image"]
    if mode == "no_named_container":
        template[0]["name"] = "other"
    if mode == "hidden":
        specs[0]["image"] = "https://user:" + MARKER + "@registry/app:v1"
    tools = ReadOnlyTools(FakeRunner(c.handle), NS, Budget())
    fetch = tools.get_workload

    def get(*args, **kwargs):
        value = fetch(*args, **kwargs)
        if mode == "wrong_template":
            return {**value, "name": "not-the-app"}
        if mode == "other_namespace":
            return {**value, "namespace": "different"}
        if mode == "missing_template":
            return {"error": "not_found"}
        return value

    tools.get_workload = get
    return tools, name


def report():
    rows = {}
    for app in APPS:
        for mode in (*MODES, *GAPS):
            for reason in REASONS if mode in MODES else REASONS[:1]:
                tools, name = setup(app, mode, reason)
                d = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
                shown = repr(d.evidence)
                kind = "Pod" if mode == "old" else "Deployment"
                container = "proxy" if mode.startswith("proxy") else app
                image = (
                    "old-release:v8"
                    if mode == "old"
                    else ("mesh-proxy:v2" if mode.startswith("proxy") else "tiktok-k8s-lab:v1")
                )
                rows.setdefault(mode if mode in MODES else "gaps", Counter()).update(
                    cases=1,
                    confirmed=int(d.cause_category == "image_unavailable"),
                    matched=int(
                        d.cause_category == "image_unavailable"
                        and f"image={image}" in d.evidence
                        and f"waiting={reason}" in d.evidence
                    ),
                    named=int(
                        name in shown
                        and "container=" + container in shown
                        and (d.object or {}).get("kind") == kind
                    ),
                    pending=int(d.status == "undetermined"),
                    leaked=int(MARKER in repr((d, tools._cache, tools.trace.events))),
                    calls=tools.budget.tool_calls,
                    reads=len(tools.runner.calls),
                )
    return rows


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
