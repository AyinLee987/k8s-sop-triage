"""Read image references only for a named, waiting container. Keep arbitrary pull errors private."""

from __future__ import annotations

import re

from triage.schema import Diagnosis

REASONS = frozenset(("ErrImagePull", "ImagePullBackOff", "ErrImageNeverPull", "InvalidImageName"))
_REFERENCE = re.compile(
    r"(?:[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?/)?"
    r"[a-z0-9][a-z0-9_.-]*(?:/[a-z0-9][a-z0-9_.-]*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[a-f0-9]{64})?"
)


def reference(value):
    """A narrow display vocabulary. No URL credentials, query strings or free text."""
    return isinstance(value, str) and len(value) <= 255 and _REFERENCE.fullmatch(value) is not None


def _named(rows, name):
    if not isinstance(rows, list) or not all(isinstance(c, dict) for c in rows):
        return None
    matches = [row for row in rows if row.get("name") == name]
    return matches[0] if len(matches) == 1 else None


def waiting_image(meta, spec, status):
    state = status.get("state")
    name = status.get("name")
    owners = meta.get("ownerReferences")
    if (
        not isinstance(state, dict)
        or set(state) != {"waiting"}
        or not isinstance(state["waiting"], dict)
        or not isinstance(state["waiting"].get("reason"), str)
        or state["waiting"]["reason"] not in REASONS
        or status.get("ready") is not False
        or not isinstance(name, str)
        or len(name) > 63
        or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", name)
        or meta.get("deletionTimestamp") is not None
        or not isinstance(owners, list)
        or len(owners) != 1
        or not isinstance(owners[0], dict)
        or owners[0].get("controller") is not True
    ):
        return None
    owner = owners[0]
    parent, pod = owner.get("name"), meta.get("name")
    if (
        owner.get("kind") not in ("ReplicaSet", "StatefulSet")
        or not isinstance(parent, str)
        or not parent
        or not isinstance(pod, str)
        or not pod.startswith(parent + "-")
    ):
        return None
    container = _named(spec.get("containers"), name)
    image = (container or {}).get("image")
    if reference(image) and status.get("image", image) == image:
        return image
    return None


def diagnosis(ab, ev, namespace):
    """The Pod image can differ from its Deployment's latest rollout. Attribute only what was observed."""
    gap = Diagnosis(
        "undetermined",
        "other",
        "容器镜像等待原因待核实",
        unknowns=["未能同时核实唯一的等待容器、Pod 镜像和同一工作负载的具名容器配置"],
    )
    pod, workload = ev.get("pod"), ev.get("workload")
    if (
        ab.branch != "image"
        or not namespace
        or not isinstance(pod, dict)
        or pod != ab.representative
        or not pod.get("name")
        or not isinstance(workload, dict)
        or "error" in workload
        or workload.get("truncated")
        or workload.get("kind") != ab.kind
        or workload.get("name") != ab.name
        or workload.get("namespace") != namespace
    ):
        return gap
    owner = pod.get("owner")
    if not isinstance(owner, str) or not (
        (
            ab.kind == "Deployment"
            and owner.startswith("ReplicaSet/")
            and owner.rsplit("-", 1)[0] == f"ReplicaSet/{ab.name}"
        )
        or (ab.kind == "StatefulSet" and owner == f"StatefulSet/{ab.name}")
    ):
        return gap
    statuses = pod.get("containers")
    if not isinstance(statuses, list) or not all(isinstance(c, dict) for c in statuses):
        return gap
    blocked = [
        c for c in statuses if isinstance(c.get("waiting_reason"), str) and c["waiting_reason"] in REASONS
    ]
    if len(blocked) != 1:
        return gap
    row = blocked[0]
    image, name = row.get("waiting_image"), row.get("name")
    if not reference(image) or not _named(statuses, name) or row.get("ready") is not False:
        return gap
    template = _named(workload.get("containers"), name)
    if not template or not reference(template.get("image")):
        return gap
    proof = [f"Pod/{pod['name']} container={name}", f"image={image}", f"waiting={row['waiting_reason']}"]
    target = {"kind": ab.kind, "name": ab.name, "namespace": namespace}
    title = f"Pod/{pod['name']} 的容器 {name} 无法使用镜像 {image}"
    if template["image"] != image:
        proof.append(f"template_image={template['image']}")
        target = {"kind": "Pod", "name": pod["name"], "namespace": namespace}
        title += "，当前模板的镜像已不同"
    return Diagnosis("root_cause_found", "image_unavailable", title, target, proof)
